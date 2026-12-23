"""Application assembly: FastAPI web app + Telegram long polling in one process."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from .analysis import ScreenshotAnalyzer, build_analyzer
from .automation import router as automation
from .automation import run_everything
from .bank_inbox import watch_inbox
from .config import Settings, load_settings
from .db import Database
from .notifier import BothSenders, Notifier, TelegramSender, UnavailableSender
from .security import LoginGuard, LoginRequired, OrderGuard, login_redirect
from .shop import CLIENTS_DIR
from . import payments, sheet
from .payment_web import router as payment_routes
from .proofs import delete_old_photos
from .phone_bank import router as phone_routes
from .web import admin, store
from .whatsapp_chat import Inbox, WhatsAppLine
from .whatsapp_chat import router as whatsapp_routes

log = logging.getLogger("order_assistant")


@dataclass
class AppDeps:
    settings: Settings
    db: Database
    analyzer: ScreenshotAnalyzer
    notifier: Notifier


class _RedactTokenFilter(logging.Filter):
    """Keep the bot token out of logs (httpx logs request URLs that contain it)."""

    def __init__(self, secret: str):
        super().__init__()
        self.secret = secret

    def filter(self, record: logging.LogRecord) -> bool:
        if self.secret:
            msg = record.getMessage()
            if self.secret in msg:
                record.msg = msg.replace(self.secret, "<hidden>")
                record.args = ()
        return True


def secret_filters(settings: Settings) -> list[_RedactTokenFilter]:
    """Meta's first check carries our word in the address, which the web server writes in its log."""
    return [_RedactTokenFilter(settings.telegram_bot_token), _RedactTokenFilter(settings.wa_verify_token)]


def configure_logging(settings: Settings, log_file: Path | None = None) -> None:
    layout = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    if log_file:
        keep = RotatingFileHandler(log_file, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
        keep.setFormatter(logging.Formatter(layout))
        logging.getLogger().addHandler(keep)
        logging.getLogger().setLevel(logging.INFO)
    else:
        logging.basicConfig(level=logging.INFO, format=layout)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # httpx INFO lines include the token URL
    for handler in logging.getLogger().handlers:
        for redact in secret_filters(settings):
            handler.addFilter(redact)


N8N_SILENT_SECONDS = 5 * 60


def app_runs_automation(settings: Settings, silent_for: float) -> bool:
    return not settings.n8n_used or bool(settings.automation_api_key) and silent_for > N8N_SILENT_SECONDS


def must_restart(service: bool, telegram_status: str) -> bool:
    """A bot that could not start stays silent for ever; stopping gets the whole program started again."""
    return service and telegram_status == "error"


async def say_alive(settings: Settings, notifier: Notifier) -> None:
    """Not called while the bot is disconnected, so the outside service also notices that."""
    sender = notifier.sender
    if isinstance(sender, BothSenders) and settings.telegram_bot_token:
        sender = sender.telegram  # staff are told through Telegram, so without it something is wrong
    if not settings.heartbeat_url or isinstance(sender, UnavailableSender):
        return
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            await client.get(settings.heartbeat_url)
    except httpx.HTTPError as exc:
        log.warning("The alive signal was not sent (%s)", type(exc).__name__)


async def _every_minute(app: FastAPI, settings: Settings, db: Database, notifier: Notifier) -> None:
    """Sends result messages that failed, asks Kashier about lost events, and stands in for n8n while it is silent."""
    while True:
        await asyncio.sleep(60)
        if must_restart(settings.service, app.state.telegram_status):
            log.error("The bot did not start. Stopping, to be started again.")
            os.kill(os.getpid(), signal.SIGTERM)
            return
        try:
            await say_alive(settings, notifier)
            if await asyncio.to_thread(db.backup_once_a_day):
                await asyncio.to_thread(delete_old_photos, db, settings)
            if not isinstance(notifier.sender, UnavailableSender):
                await notifier.resend_failed()
                await sheet.send_day(db, settings, notifier)
                if app_runs_automation(settings, time.monotonic() - app.state.n8n_seen):
                    await run_everything(db, settings, notifier)
            await sheet.push(db, settings, notifier)
            if app.state.whatsapp:
                await app.state.whatsapp.wake()
            if settings.kashier_mode in ("test", "live"):
                await payments.check_waiting(db, settings, notifier)
        except Exception:  # noqa: BLE001 - keep trying next minute
            log.exception("The background check failed")


def create_app(settings: Settings | None = None, *, start_telegram: bool = True, whatsapp_transport=None) -> FastAPI:
    """`whatsapp_transport` lets tests plug in a pretend Meta (no network)."""
    settings = settings or load_settings()
    settings.ensure_dirs()
    db = Database(settings.db_path)
    db.init_schema()
    notifier = Notifier(db, UnavailableSender())
    deps = AppDeps(settings, db, build_analyzer(settings, db), notifier)

    def bot_deps():
        from .ai_chat import ClaudeBrain
        from .conversation import BotDeps
        from .local_ai import LocalBrain
        brain = (ClaudeBrain(settings) if settings.anthropic_api_key
                 else LocalBrain(settings) if settings.local_ai_model else None)
        return BotDeps(db, settings, deps.analyzer, notifier, brain)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        telegram_app = None
        app.state.bot_username = settings.telegram_bot_username
        app.state.telegram_status = "disabled"
        if start_telegram and settings.telegram_enabled and settings.telegram_bot_token:
            from .bot import build_application

            try:
                telegram_app = build_application(settings, bot_deps())
                await telegram_app.initialize()
                me = await telegram_app.bot.get_me()
                app.state.bot_username = settings.telegram_bot_username or me.username
                if settings.telegram_bot_username and me.username.lower() != settings.telegram_bot_username.lower():
                    log.warning("TELEGRAM_BOT_USERNAME=%s but the token belongs to @%s; using @%s",
                                settings.telegram_bot_username, me.username, me.username)
                    app.state.bot_username = me.username
                notifier.sender = TelegramSender(telegram_app.bot)
                await telegram_app.start()
                await telegram_app.updater.start_polling(allowed_updates=["message", "callback_query"])
                app.state.telegram_status = "connected"
                log.info("Telegram polling started as @%s", app.state.bot_username)
            except Exception as exc:  # noqa: BLE001 - keep the web demo usable without Telegram
                log.error("Telegram could not start (%s). The web app keeps running.", type(exc).__name__)
                app.state.telegram_status = "error"
                telegram_app = None
        elif start_telegram and settings.telegram_enabled:
            log.warning("TELEGRAM_BOT_TOKEN is not set: storefront and dashboard work, Telegram is off.")
            app.state.telegram_status = "missing_token"
        if settings.whatsapp_on:
            line = WhatsAppLine(settings, db, whatsapp_transport)
            notifier.sender = BothSenders(notifier.sender, line)
            app.state.whatsapp = Inbox(bot_deps(), line)
            await app.state.whatsapp.wake()  # whatever was waiting when the program stopped
            log.info("WhatsApp is on")
        log.info("Shop: %s. Conversation: %s", settings.shop.name, settings.brain_name or "built-in rules")
        log.info("Analysis mode: %s", "SIMULATION (demo)" if settings.is_simulation else settings.analysis_mode)
        watchers = [asyncio.create_task(_every_minute(app, settings, db, notifier)),
                    asyncio.create_task(watch_inbox(db, settings, notifier))]
        try:
            yield
        finally:
            for watcher in watchers:
                watcher.cancel()
                with suppress(asyncio.CancelledError):
                    await watcher
            if app.state.whatsapp:
                await app.state.whatsapp.close()
            if telegram_app is not None:
                log.info("Stopping Telegram polling...")
                if telegram_app.updater and telegram_app.updater.running:
                    await telegram_app.updater.stop()
                if telegram_app.running:
                    await telegram_app.stop()
                await telegram_app.shutdown()

    app = FastAPI(title=settings.shop.name, lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.deps = deps
    app.state.n8n_seen = time.monotonic()
    app.state.login_guard = LoginGuard()
    app.state.order_guard = OrderGuard()
    app.state.bot_username = settings.telegram_bot_username
    app.state.telegram_status = "disabled"
    app.state.whatsapp = None
    app.add_middleware(SessionMiddleware, secret_key=settings.session_secret, session_cookie=f"{settings.shop.slug}-session",
                       same_site="strict", https_only=bool(settings.public_url), max_age=8 * 3600)
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
    app.include_router(store)
    app.include_router(admin)
    app.include_router(automation)
    app.include_router(payment_routes)
    app.include_router(phone_routes)
    app.include_router(whatsapp_routes)

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, exc: LoginRequired):
        return login_redirect()

    @app.get("/healthz", response_class=HTMLResponse)
    async def healthz():
        return "ok"

    @app.get("/favicon.ico")
    async def favicon():
        return RedirectResponse("/favicon.svg")

    @app.get("/favicon.svg")
    async def favicon_svg():
        shop = settings.shop
        icon = CLIENTS_DIR / shop.slug / "icon.svg"
        if icon.is_file():
            return Response(icon.read_bytes(), media_type="image/svg+xml")
        return Response(media_type="image/svg+xml", content=(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="7" fill="#24221f"/>'
            f'<text x="16" y="21" font-family="Georgia,serif" font-size="13" text-anchor="middle" fill="{shop.accent or "#c9a96e"}">'
            f'{shop.monogram}</text></svg>'))

    return app
