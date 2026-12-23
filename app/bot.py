"""Telegram bot (python-telegram-bot, long polling - no webhook or tunnel needed). The conversation is in conversation.py."""

from __future__ import annotations

import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationBuilder,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from . import conversation as C
from . import messages_ar as M
from .config import Settings
from .conversation import BotDeps, main_keyboard
from .db import now_iso

log = logging.getLogger(__name__)


def _deps(context: ContextTypes.DEFAULT_TYPE) -> BotDeps:
    return context.application.bot_data["deps"]


# --- duplicate update protection --------------------------------------------

async def dedupe_updates(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Runs first (group -1). An update id already processed is dropped."""
    deps = _deps(context)
    with deps.db.transaction() as conn:
        cur = conn.execute("INSERT OR IGNORE INTO processed_updates(update_id, processed_at) VALUES (?, ?)",
                           (update.update_id, now_iso()))
    if cur.rowcount == 0:
        log.info("Skipping duplicate update %s", update.update_id)
        raise ApplicationHandlerStop


# --- handlers ----------------------------------------------------------------

async def on_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await C.on_start(_deps(context), update.effective_user, update.effective_chat, context.args[0] if context.args else "")


async def on_photo_or_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps, message, chat = _deps(context), update.effective_message, update.effective_chat
    if message.photo:
        file_ref = message.photo[-1]  # largest size
    elif message.document and (message.document.mime_type or "").startswith("image/"):
        file_ref = message.document
    else:
        await C.refuse_file(deps, chat)
        return
    if file_ref.file_size and file_ref.file_size > deps.settings.max_upload_bytes:
        await C.refuse_file(deps, chat)
        return

    async def download() -> bytes:
        return bytes(await (await file_ref.get_file()).download_as_bytearray())

    await C.on_picture(deps, update.effective_user, chat, download)


async def on_other_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps, message, chat = _deps(context), update.effective_message, update.effective_chat
    if message and (message.video or message.audio or message.voice or message.sticker or message.document):
        await C.refuse_file(deps, chat)
        return
    await C.on_anything_else(deps, update.effective_user, chat)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await C.on_text(_deps(context), update.effective_user, update.effective_chat, update.effective_message.text or "")


async def on_status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await C.show_status(_deps(context), update.effective_user, update.effective_chat)


async def on_orders_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await C.send_order_picker(_deps(context), update.effective_chat, update.effective_user.id, M.CHOOSE_ORDER)


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    await C.on_button(_deps(context), update.effective_user, update.effective_chat, query.data or "")


async def on_myid_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Shows the chat id to put in STAFF_CHAT_ID."""
    chat = update.effective_chat
    await chat.send_message(M.MY_ID.format(chat_id=chat.id), parse_mode=ParseMode.HTML)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Telegram handler error", exc_info=context.error)


def build_application(settings: Settings, deps: BotDeps, request=None) -> Application:
    """`request` lets tests plug in a fake Telegram transport (no network)."""
    builder = (
        ApplicationBuilder()
        .token(settings.telegram_bot_token)
        .concurrent_updates(False)  # process one update at a time: simple and predictable for a demo
    )
    if request is not None:
        builder = builder.request(request).get_updates_request(request)
    app = builder.build()
    app.bot_data["deps"] = deps
    app.add_handler(TypeHandler(Update, dedupe_updates), group=-1)
    app.add_handler(CommandHandler("start", on_start))
    app.add_handler(CommandHandler("status", on_status_command))
    app.add_handler(CommandHandler("orders", on_orders_command))
    app.add_handler(CommandHandler("myid", on_myid_command))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, on_photo_or_document))
    # An AI reply takes seconds, so other customers are served meanwhile.
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text, block=deps.brain is None))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, on_other_message))
    app.add_error_handler(on_error)
    return app


def deep_link(bot_username: str, start_token: str) -> str:
    return f"https://t.me/{bot_username}?start={start_token}"


__all__ = ["BotDeps", "build_application", "deep_link", "main_keyboard"]
