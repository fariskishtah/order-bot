"""Application settings, loaded from environment variables (.env)."""

from __future__ import annotations

import importlib.util
import os
import re
import secrets
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import dotenv_values

from .shop import CLIENTS_DIR, DEFAULT_CLIENT, Shop, load_shop

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CAIRO = ZoneInfo("Africa/Cairo")


@dataclass
class Settings:
    # Telegram
    telegram_bot_token: str = ""
    telegram_bot_username: str = ""
    telegram_enabled: bool = True

    # Web / admin
    host: str = "127.0.0.1"
    port: int = 8000
    public_url: str = ""  # https address on the internet; empty = this computer only
    admin_password: str = ""
    session_secret: str = field(default_factory=lambda: secrets.token_urlsafe(32))

    service: bool = False  # started with --service: something else starts it again when it stops

    # Storage
    data_dir: Path = PROJECT_ROOT / "data"
    fixtures_dir: Path = PROJECT_ROOT / "fixtures" / "screenshots"

    # The shop: brand, products, prices, accounts, policies (clients/<name>/shop.toml)
    shop: Shop = field(default_factory=load_shop)
    env_file: Path = PROJECT_ROOT / ".env"

    # Rules
    clock_tolerance_minutes: int = 10
    max_upload_bytes: int = 8 * 1024 * 1024
    max_failed_attempts: int = 2

    # n8n automation (off until automation_api_key is set)
    automation_api_key: str = ""
    n8n_webhook_key: str = ""  # used by the demo panel to play the bank's phone
    n8n_url: str = "http://127.0.0.1:5678"
    n8n_used: bool = True  # N8N=off: this app does the reminders, alerts and digests by itself
    staff_chat_id: int = 0
    reminder_minutes: int = 45
    expiry_hours: int = 24
    auto_confirm: bool = False  # confirm when the bank reports the money
    heartbeat_url: str = ""  # an outside service that warns the owner when this app stops calling it
    keep_photos_days: int = 0  # delete customers' photos this long after the order is finished; 0 keeps them
    unique_deposit: bool | str = False  # open orders ask for 101, 102... or with "piastres" 100.11, 100.12..., so the amount alone says who paid
    match_without_reference: bool = False  # see matching.py: amount + time, when nobody else could have paid
    part_payment_minutes: int = 5  # transfers from one person this close together are one payment
    wait_for_money_minutes: int = 10
    staff_remind_minutes: int = 60  # staff did not decide: remind them once and tell the customer
    bank_sms_folder: Path | None = None  # where the owner's phone saves the bank's messages
    bank_sms_sender: str = ""  # the bank's sender name; the phone writes the sender on the first line of each file
    bank_phone_key: str = ""  # shared with the shop's Android phone, which signs each bank message with it
    bank_sms_account: str = ""  # last digits of the receiving account, as the bank writes them

    # InstaPay through Kashier: "" (off), "simulation" (practice, demo shops only), "test" or "live"
    kashier_mode: str = ""
    kashier_mid: str = ""
    kashier_api_key: str = ""     # Payment API Key: signs requests and proves events
    kashier_secret_key: str = ""  # Secret Key: looks up a payment when an event got lost

    # WhatsApp (Meta's Cloud API). Staff stay on Telegram.
    whatsapp_on: bool = False
    whatsapp_test: bool = False   # connected, but the order page still sends customers to Telegram
    wa_token: str = ""            # the system user's token
    wa_app_secret: str = ""       # proves that an event came from Meta
    wa_phone_number_id: str = ""
    wa_verify_token: str = ""     # our own word, for Meta's first check of the address
    wa_number: str = ""           # the shop's WhatsApp number, for the link on the order page
    wa_app_id: str = ""           # this and the next are used by whatsapp_setup.py only
    wa_waba_id: str = ""

    # Screenshot analysis
    analysis_mode: str = "simulation"  # "simulation", "local" or "anthropic"
    anthropic_api_key: str = ""
    vision_model: str = "claude-opus-5-5"
    vision_timeout_seconds: float = 45.0

    # Conversation. Without a key the bot answers from its built-in rules.
    chat_model: str = "claude-opus-5-6"
    chat_timeout_seconds: float = 40.0
    chat_daily_limit: int = 60  # AI replies per customer per day; after that the built-in rules answer
    # Free AI on this computer (Ollama). Used when there is no Claude key; empty = off.
    local_ai_model: str = ""
    local_ai_url: str = "http://127.0.0.1:11434"
    local_ai_timeout_seconds: float = 60.0

    @property
    def base_url(self) -> str:
        return self.public_url or f"http://{self.host}:{self.port}"

    @property
    def kashier_on(self) -> bool:
        return bool(self.kashier_mode)

    @property
    def brain_name(self) -> str:
        return self.chat_model if self.anthropic_api_key else self.local_ai_model

    @property
    def db_path(self) -> Path:
        return self.data_dir / ("scent_maison_demo.sqlite3" if self.shop.slug == DEFAULT_CLIENT else "shop.sqlite3")

    @property
    def deposit_piastres(self) -> int:
        return self.shop.deposit_piastres

    @property
    def expected_recipients(self) -> tuple[str, ...]:
        return self.shop.accounts

    @property
    def recipient_display(self) -> str:
        return self.shop.accounts[0]

    @property
    def recipient_holder_name(self) -> str:
        return self.shop.holder_name

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def is_simulation(self) -> bool:
        return self.analysis_mode == "simulation"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)


def client_paths(client: str) -> tuple[Path, Path]:
    """(.env, data folder). Each client has its own, so secrets and customers never mix."""
    if client == DEFAULT_CLIENT:
        return PROJECT_ROOT / ".env", PROJECT_ROOT / "data"
    home = CLIENTS_DIR / client
    return home / ".env", home / "data"


def has_server_reader() -> bool:
    return bool(shutil.which("tesseract") and importlib.util.find_spec("rapidocr"))


def need_reader(settings: Settings) -> None:
    """Asked before a shop starts, so that a missing reader is seen at once and not at the first customer's picture."""
    if settings.analysis_mode == "local" and sys.platform != "darwin" and not has_server_reader():
        raise SystemExit("ANALYSIS_MODE=local needs the free receipt reader, which is not installed on this computer: Tesseract, and "
                         "tools/first_setup.py --reader (docs/handoff, chapter 2 or 3). For practice set ANALYSIS_MODE=simulation in .env.")


def load_settings(client: str | None = None) -> Settings:
    client = client or os.getenv("CLIENT", "").strip() or DEFAULT_CLIENT
    shop = load_shop(client)
    env_file, default_data = client_paths(client)
    env = {k: (v or "").strip() for k, v in {**dotenv_values(env_file), **os.environ}.items()}

    def text(name: str, default: str = "") -> str:
        return env.get(name) or default

    def number(name: str, default: int) -> int:
        return int(text(name, str(default)))

    def flag(name: str, default: bool) -> bool:
        return text(name, str(default)).lower() in {"1", "true", "yes", "on"}

    mode = text("ANALYSIS_MODE", "simulation").lower()
    if mode not in {"simulation", "local", "anthropic"}:
        raise ValueError("ANALYSIS_MODE must be 'simulation', 'local' or 'anthropic'")
    public_url = text("PUBLIC_URL").rstrip("/")
    if public_url and not (public_url.startswith("https://") and len(text("ADMIN_PASSWORD")) >= 12 and len(text("SESSION_SECRET")) >= 32):
        raise ValueError("PUBLIC_URL must start with https://, and needs an ADMIN_PASSWORD of 12+ and a SESSION_SECRET of 32+ characters")
    if text("BANK_PHONE_KEY") and not (len(text("BANK_PHONE_KEY")) >= 32 and text("BANK_SMS_SENDER")):
        raise ValueError("BANK_PHONE_KEY must have 32+ characters, and needs BANK_SMS_SENDER")
    kashier = {name: text(f"KASHIER_{name.upper()}") for name in ("mode", "mid", "api_key", "secret_key")}
    kashier["mode"] = kashier["mode"].lower()
    if kashier["mode"] not in {"", "simulation", "test", "live"}:
        raise ValueError("KASHIER_MODE must be empty, 'simulation', 'test' or 'live'")
    if kashier["mode"] in {"test", "live"} and not all(kashier.values()):
        raise ValueError("KASHIER_MID, KASHIER_API_KEY and KASHIER_SECRET_KEY are needed for this KASHIER_MODE")
    if (kashier["mode"] == "simulation" and not shop.demo) or (kashier["mode"] == "live" and shop.demo):
        raise ValueError("KASHIER_MODE: a demo shop cannot take live money, and a real shop cannot use 'simulation'")
    if kashier["mode"] == "simulation":
        kashier["api_key"] = secrets.token_urlsafe(32)
    whatsapp = {name: text(name.upper()) for name in ("wa_token", "wa_app_secret", "wa_phone_number_id", "wa_verify_token", "wa_number",
                                                      "wa_app_id", "wa_waba_id")}
    whatsapp["wa_number"] = re.sub(r"\D", "", whatsapp["wa_number"])
    whatsapp_mode = text("WHATSAPP").lower()
    if whatsapp_mode not in {"", "off", "test", "on"}:
        raise ValueError("WHATSAPP must be empty, 'test' or 'on'")
    whatsapp_on = whatsapp_mode in {"test", "on"}
    if whatsapp_on:
        missing = [name.upper() for name, value in whatsapp.items() if not value and name not in ("wa_app_id", "wa_waba_id")]
        if missing := missing + ([] if public_url else ["PUBLIC_URL"]):
            raise ValueError(f"WHATSAPP is on but these are empty: {', '.join(missing)}")
    return Settings(
        **whatsapp, whatsapp_on=whatsapp_on, whatsapp_test=whatsapp_mode == "test",
        **{f"kashier_{name}": value for name, value in kashier.items()},
        shop=shop,
        env_file=env_file,
        telegram_bot_token=text("TELEGRAM_BOT_TOKEN"),
        telegram_bot_username=text("TELEGRAM_BOT_USERNAME").lstrip("@"),
        telegram_enabled=flag("TELEGRAM_ENABLED", True),
        host=text("HOST", "127.0.0.1"),
        port=number("PORT", 8000),
        public_url=public_url,
        admin_password=text("ADMIN_PASSWORD"),
        session_secret=text("SESSION_SECRET") or secrets.token_urlsafe(32),
        data_dir=Path(text("DATA_DIR")) if text("DATA_DIR") else default_data,
        clock_tolerance_minutes=number("CLOCK_TOLERANCE_MINUTES", 10),
        max_upload_bytes=number("MAX_UPLOAD_MB", 8) * 1024 * 1024,
        max_failed_attempts=number("MAX_FAILED_ATTEMPTS", 2),
        automation_api_key=text("AUTOMATION_API_KEY"),
        n8n_webhook_key=text("N8N_WEBHOOK_KEY"),
        n8n_url=text("N8N_URL", "http://127.0.0.1:5678"),
        n8n_used=text("N8N", "on").lower() != "off",
        staff_chat_id=number("STAFF_CHAT_ID", 0),
        reminder_minutes=number("REMINDER_MINUTES", 45),
        expiry_hours=number("EXPIRY_HOURS", 24),
        auto_confirm=flag("AUTO_CONFIRM", False),
        heartbeat_url=text("HEARTBEAT_URL"),
        keep_photos_days=number("KEEP_PHOTOS_DAYS", 0),
        # On by itself where the amount alone may decide: then two customers must not be asked for the same one.
        unique_deposit="piastres" if text("UNIQUE_DEPOSIT").lower() == "piastres"
        else flag("UNIQUE_DEPOSIT", flag("AUTO_CONFIRM", False) and flag("MATCH_WITHOUT_REFERENCE", False)),
        match_without_reference=flag("MATCH_WITHOUT_REFERENCE", False),
        part_payment_minutes=number("PART_PAYMENT_MINUTES", 5),
        staff_remind_minutes=number("STAFF_REMIND_MINUTES", 60),
        wait_for_money_minutes=number("WAIT_FOR_MONEY_MINUTES", 10),
        bank_sms_folder=Path(text("BANK_SMS_FOLDER")).expanduser() if text("BANK_SMS_FOLDER") else None,
        bank_sms_sender=text("BANK_SMS_SENDER"),
        bank_phone_key=text("BANK_PHONE_KEY"),
        bank_sms_account=text("BANK_SMS_ACCOUNT"),
        analysis_mode=mode,
        anthropic_api_key=text("ANTHROPIC_API_KEY"),
        vision_model=text("VISION_MODEL", "claude-opus-5-5"),
        vision_timeout_seconds=float(text("VISION_TIMEOUT_SECONDS", "45")),
        chat_model=text("CHAT_MODEL", "claude-opus-5-6"),
        chat_daily_limit=number("CHAT_DAILY_LIMIT", 60),
        local_ai_model=text("LOCAL_AI_MODEL"),
        local_ai_url=text("LOCAL_AI_URL", "http://127.0.0.1:11434"),
        local_ai_timeout_seconds=float(text("LOCAL_AI_TIMEOUT_SECONDS", "60")),
    )
