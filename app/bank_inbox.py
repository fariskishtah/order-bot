"""Bank messages that the owner's phone saves as text files in a private folder (iCloud Drive).

The phone needs no network access to this computer. A file is deleted once its transfer is stored; anything
else is moved to `not-understood` and changes nothing.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from pathlib import Path

from .analysis.local_ocr import clean
from .config import CAIRO, Settings
from .db import Database, utcnow
from .notifier import Notifier
from .settlement import SmsNotUnderstood, SmsUnreadable, parse_bank_sms, record_transfer, settle, tell_unreadable

log = logging.getLogger("order_assistant.bank_inbox")
ASIDE = "not-understood"
MAX_BYTES = 4000


def _files(folder: Path) -> list[Path]:
    try:
        return sorted(f for f in folder.iterdir() if f.is_file() and not f.is_symlink()
                      and (not f.name.startswith(".") or f.name.endswith(".txt")))
    except OSError:
        return []


def _set_aside(file: Path) -> None:
    aside = file.parent / ASIDE
    aside.mkdir(exist_ok=True)
    target, n = aside / file.name, 1
    while target.exists():
        target, n = aside / f"{file.stem}-{n}{file.suffix}", n + 1
    file.rename(target)


def _same_name(a: str, b: str) -> bool:
    return " ".join(clean(a).split()).casefold() == " ".join(clean(b).split()).casefold()


def _names_account(text: str, account: str) -> bool:
    """xxx1234, ****1234, or "account no. 1234" and "to 1234" at banks that hide nothing."""
    before = r"(?:[xX*#]+\s*|(?:حساب\w*|على|account|\bon)\D{0,20})"
    return bool(re.search(rf"{before}(?<!\d){re.escape(account)}(?!\d)", text, re.I))


def read_message(sender: str, text: str, settings: Settings, arrived: datetime | None = None) -> dict:
    """The transfer in a bank message, or SmsNotUnderstood when it is not from our bank or not about our account."""
    if settings.bank_sms_sender and not _same_name(sender, settings.bank_sms_sender):
        raise SmsNotUnderstood("not from the bank")
    if settings.bank_sms_account and not _names_account(clean(text), settings.bank_sms_account):
        raise SmsNotUnderstood("not about our account")
    try:
        return parse_bank_sms(text, arrived)
    except OverflowError as exc:
        raise SmsNotUnderstood("not a text message") from exc


def _read(file: Path, settings: Settings) -> dict:
    with file.open("rb") as handle:  # iCloud downloads the file here if it is not on this computer yet
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise SmsNotUnderstood("too long")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SmsNotUnderstood("not a text message") from exc
    sender = ""
    if settings.bank_sms_sender:  # the shortcut writes the sender on the first line
        sender, _, text = text.partition("\n")
    arrived = min(datetime.fromtimestamp(file.stat().st_mtime, CAIRO), utcnow())  # the phone saved it as soon as it came
    return read_message(sender, text, settings, arrived)


async def read_inbox(db: Database, settings: Settings, notifier: Notifier) -> list[str]:
    """Stores the transfers in new files and returns the orders they confirmed."""
    folder = settings.bank_sms_folder
    if folder is None:
        return []
    new = False
    for file in await asyncio.to_thread(_files, folder):
        try:
            try:
                transfer = await asyncio.to_thread(_read, file, settings)
            except SmsNotUnderstood as exc:
                log.warning("A bank message was not understood (%s); it is in %s", exc, ASIDE)
                await asyncio.to_thread(_set_aside, file)
                if isinstance(exc, SmsUnreadable):
                    await tell_unreadable(settings, notifier)
                continue
            new = record_transfer(db, **transfer) or new
            await asyncio.to_thread(file.unlink)
        except OSError as exc:  # still downloading, or offline: the next round tries again
            log.warning("A bank message could not be read yet (%s)", type(exc).__name__)
    return await settle(db, settings, notifier) if new else []


async def watch_inbox(db: Database, settings: Settings, notifier: Notifier, every_seconds: int = 10) -> None:
    while True:
        try:
            await read_inbox(db, settings, notifier)
        except Exception:  # noqa: BLE001 - keep reading later messages
            log.exception("Reading the bank messages failed")
        await asyncio.sleep(every_seconds)
