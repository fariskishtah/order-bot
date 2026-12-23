"""Customer notifications with a delivery record for every attempt.

Order state is always committed *before* a notification is attempted, so a
Telegram failure never loses an approval. Delivery is at-least-once on retry:
if Telegram times out after actually delivering, a manual retry can produce a
duplicate message. We do not claim exactly-once delivery.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from .db import Database, add_audit, now_iso, on_whatsapp, utcnow

log = logging.getLogger(__name__)
MAX_TRIES = 5
MUST_ARRIVE = ("order_confirmed", "payment_failed", "order_cancelled", "replacement_requested", "proof_rejected")


class MessageSender(Protocol):
    async def send(self, chat_id: int, text: str, reply_markup: Any = None) -> int:
        """Send an HTML-formatted message; return the Telegram message id."""


class TelegramSender:
    def __init__(self, bot):
        self.bot = bot

    async def send(self, chat_id: int, text: str, reply_markup: Any = None) -> int:
        msg = await self.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML",
                                          reply_markup=reply_markup, disable_web_page_preview=True)
        return msg.message_id


    async def send_file(self, chat_id: int, data: bytes, name: str, caption: str) -> None:
        await self.bot.send_document(chat_id=chat_id, document=data, filename=name, caption=caption)


class UnavailableSender:
    """Used when no bot token is configured: every send fails and is recorded."""

    async def send(self, chat_id: int, text: str, reply_markup: Any = None) -> int:
        raise RuntimeError("Telegram bot is not configured (TELEGRAM_BOT_TOKEN missing)")


class OutsideWindow(Exception):
    """WhatsApp: 24 hours passed since the customer wrote, so only an approved text may be sent."""


class BothSenders:
    """Staff and Telegram customers through Telegram, WhatsApp customers through WhatsApp."""

    def __init__(self, telegram: MessageSender, whatsapp):
        self.telegram, self.whatsapp = telegram, whatsapp

    async def send(self, chat_id: int, text: str, reply_markup: Any = None) -> int | str:
        return await (self.whatsapp if on_whatsapp(chat_id) else self.telegram).send(chat_id, text, reply_markup)

    async def send_file(self, chat_id: int, data: bytes, name: str, caption: str) -> None:
        await self.telegram.send_file(chat_id, data, name, caption)

    async def send_late(self, chat_id: int, kind: str, order_id: int | None) -> str:
        return await self.whatsapp.send_late(chat_id, kind, order_id)


@dataclass
class SendOutcome:
    notification_id: int | None
    status: str           # sent | failed | duplicate_skipped
    error: str | None = None


class Notifier:
    def __init__(self, db: Database, sender: MessageSender):
        self.db = db
        self.sender = sender

    async def notify(self, order_id: int | None, chat_id: int, kind: str, text: str, *,
                     dedupe_key: str | None = None, reply_markup: Any = None) -> SendOutcome:
        with self.db.transaction() as conn:
            if dedupe_key:
                existing = conn.execute("SELECT id, status FROM notifications WHERE dedupe_key = ?", (dedupe_key,)).fetchone()
                if existing:
                    return SendOutcome(existing["id"], "duplicate_skipped")
            cur = conn.execute(
                "INSERT INTO notifications(order_id, chat_id, kind, body, dedupe_key, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'pending', ?)",
                (order_id, chat_id, kind, text, dedupe_key, now_iso()),
            )
            notification_id = cur.lastrowid
        return await self._attempt(notification_id, chat_id, text, reply_markup)

    async def retry(self, notification_id: int, reply_markup: Any = None) -> SendOutcome:
        row = self.db.one("SELECT * FROM notifications WHERE id = ?", (notification_id,))
        if row is None:
            raise LookupError("notification not found")
        if row["status"] != "failed":
            return SendOutcome(notification_id, row["status"])
        return await self._attempt(notification_id, row["chat_id"], row["body"], reply_markup)

    async def resend_failed(self, now: datetime | None = None) -> None:
        """Results the customer or staff must hear, when sending failed. A rare repeat is better than silence."""
        since = ((now or utcnow()) - timedelta(days=1)).isoformat(timespec="seconds")
        kinds = ", ".join("?" * len(MUST_ARRIVE))
        for row in self.db.all(f"SELECT id FROM notifications WHERE status = 'failed' AND attempts < ? AND created_at >= ? "
                               f"AND (kind IN ({kinds}) OR dedupe_key LIKE 'money:%' OR dedupe_key LIKE 'money\\_wait:%' ESCAPE '\\') ORDER BY id", (MAX_TRIES, since, *MUST_ARRIVE)):
            await self.retry(row["id"])

    async def _attempt(self, notification_id: int, chat_id: int, text: str, reply_markup: Any) -> SendOutcome:
        try:
            try:
                message_id = await self.sender.send(chat_id, text, reply_markup)
            except OutsideWindow:
                about = self.db.one("SELECT kind, order_id FROM notifications WHERE id = ?", (notification_id,))
                message_id = await self.sender.send_late(chat_id, about["kind"], about["order_id"])
        except Exception as exc:  # noqa: BLE001 - record any delivery failure, never raise into callers
            error = f"{type(exc).__name__}: {exc}"[:300]
            log.warning("Notification %s failed: %s", notification_id, error)
            with self.db.transaction() as conn:
                conn.execute("UPDATE notifications SET status='failed', attempts=attempts+1, last_error=? WHERE id=?",
                             (error, notification_id))
                order_id = conn.execute("SELECT order_id FROM notifications WHERE id=?", (notification_id,)).fetchone()[0]
                add_audit(conn, order_id, "system", "notification_failed", notification_id=notification_id, error=error)
            return SendOutcome(notification_id, "failed", error)
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE notifications SET status='sent', attempts=attempts+1, last_error=NULL, "
                "telegram_message_id=?, sent_at=? WHERE id=?",
                (message_id, now_iso(), notification_id),
            )
        return SendOutcome(notification_id, "sent")
