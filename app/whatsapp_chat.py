"""WhatsApp as a second way to talk to the same bot: receive, reply, and the texts Meta must approve.

Off until WHATSAPP=on in the shop's .env. The message shapes and Meta's limits are in whatsapp.py.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response

from . import conversation as C
from . import messages_ar as M
from . import orders as O
from . import whatsapp as W
from .config import Settings
from .db import FIRST_WHATSAPP_ID, Database, add_audit, now_iso, utcnow
from .matching import still_due
from .money import format_egp
from .notifier import OutsideWindow

log = logging.getLogger(__name__)
router = APIRouter()
GRAPH = "https://graph.facebook.com/v27.0"
MAX_BYTES = 3 * 1024 * 1024  # Meta's own maximum for one event
MAX_TRIES = 3
LET_GO = {4, 80007, 130429, 131000, 131016, 131056}  # Meta is busy or we are too fast: the same message may pass in a moment
CODE = re.compile(r"(?<![\w-])[A-Za-z0-9_-]{32}(?![\w-])")
QR_DAYS = 25  # Meta keeps an uploaded picture for 30

# Submitted once per shop with whatsapp_setup.py, as Utility. Used only when the customer has been silent for 24 hours.
TEMPLATES = {
    "order_confirmed": "تم تأكيد طلبك رقم {{1}} ✅ الباقي {{2}} عند الاستلام، وهنكلمك لتحديد ميعاد التوصيل.",
    "deposit_reminder": "طلبك رقم {{1}} لسه مستني {{2}} من العربون. بعد التحويل ابعت صورته هنا.",
    "deposit_part": "وصل {{1}} من عربون طلبك رقم {{2}}، والفاضل {{3}} علشان نأكده.",
    "new_picture_needed": "محتاجين صورة تحويل أوضح لطلبك رقم {{1}}. ابعتها هنا من فضلك.",
    "order_cancelled": "طلبك رقم {{1}} اتلغى. لو حوّلت العربون أو عندك أي سؤال، ابعتلنا هنا.",
}
LANGUAGE = "ar"


class WhatsAppError(Exception):
    def __init__(self, code: int, message: str = ""):
        super().__init__(f"{code}: {message}"[:200])
        self.code = code


class TooBig(Exception):
    pass


def late_text(db: Database, kind: str, order_id: int | None) -> tuple[str, list[str]] | None:
    """The approved text for a message that is no longer allowed as free text. None: there is none for it."""
    order = O.get_order(db, order_id) if order_id else None
    if order is None:
        return None
    number = order["order_number"]
    with db.connect() as conn:
        due = format_egp(still_due(conn, order))
    return {
        "order_confirmed": ("order_confirmed", [number, format_egp(O.left_to_collect(db, order))]),
        "proof_reminder": ("deposit_reminder", [number, due]),
        "part_payment": ("deposit_part", [format_egp(O.money_received(db, order_id)), number, due]),
        "replacement_requested": ("new_picture_needed", [number]),
        "proof_rejected": ("new_picture_needed", [number]),
        "order_cancelled": ("order_cancelled", [number]),
        "order_expired": ("order_cancelled", [number]),
    }.get(kind)


def shape(body: str, reply_markup: Any = None) -> dict:
    """Telegram's keyboard as WhatsApp allows it: one link button, or up to three buttons, or a list. Not a mix."""
    keys = [key for row in reply_markup.inline_keyboard for key in row] if reply_markup else []
    link = next((k for k in keys if k.url), None)
    taps = [(k.callback_data, k.text) for k in keys if k.callback_data]
    if link and len(body) <= 1024:
        return W.link_button(body, link.text, link.url)
    if taps and not link and len(body) <= 1024:
        if len(taps) <= 3 and all(len(title) <= 20 for _, title in taps):
            return W.buttons(body, taps)
        rows = [(id, *(part[:most] for part, most in zip((title + " — ").split(" — ", 1), (24, 72)))) for id, title in taps[:10]]
        return W.menu(body, "اختار", [(id, title, more.removesuffix(" — ")) for id, title, more in rows])
    tail = f"\n\n{link.text}:\n{link.url}" if link else ""
    return W.text(body[:4096 - len(tail)] + tail)


class WhatsAppLine:
    """The shop's number at Meta."""

    waits = (1, 3)  # seconds before trying again when Meta is busy

    def __init__(self, settings: Settings, db: Database, transport: httpx.AsyncBaseTransport | None = None):
        self.settings, self.db = settings, db
        self.http = httpx.AsyncClient(timeout=20, transport=transport, headers={"Authorization": f"Bearer {settings.wa_token}"})

    async def _ask(self, method: str, path: str, **kw) -> dict:
        for wait in (*self.waits, None):
            try:
                answer = await self.http.request(method, f"{GRAPH}/{path}", **kw)
            except (httpx.ConnectError, httpx.ConnectTimeout):  # nothing was sent, so trying again cannot repeat a message
                if wait is None:
                    raise
            else:
                try:
                    body = answer.json()
                except ValueError:
                    body = {}
                if answer.is_success:
                    return body
                error = body.get("error") or {}
                code = error.get("code", answer.status_code)
                if wait is None or not (code in LET_GO or answer.status_code >= 500):
                    raise WhatsAppError(code, str(error.get("message", "")))
            await asyncio.sleep(wait)
        raise AssertionError("unreachable")

    async def _post(self, person: sqlite3.Row, content: dict) -> str:
        user_id = "" if person["user_id"].startswith("phone:") else person["user_id"]
        answer = await self._ask("POST", f"{self.settings.wa_phone_number_id}/messages",
                                 json={"messaging_product": "whatsapp", **W.address(user_id, person["phone"]), **content})
        return answer["messages"][0]["id"]

    def _person(self, person_id: int) -> sqlite3.Row:
        person = self.db.one("SELECT * FROM wa_people WHERE id = ?", (person_id,))
        if person is None:
            raise LookupError("no such WhatsApp customer")
        return person

    async def post(self, person_id: int, content: dict) -> str:
        return await self._post(self._person(person_id), content)

    # What the notifier uses
    async def send(self, person_id: int, text: str, reply_markup: Any = None) -> str:
        person = self._person(person_id)
        if not W.can_write_freely(datetime.fromtimestamp(person["last_in"], timezone.utc), utcnow()):
            raise OutsideWindow
        return await self._post(person, shape(W.plain(text), reply_markup))

    async def send_late(self, person_id: int, kind: str, order_id: int | None) -> str:
        late = late_text(self.db, kind, order_id)
        if late is None:
            raise OutsideWindow(f"24 hours passed since the customer wrote, and '{kind}' has no approved text")
        return await self._post(self._person(person_id), W.template(late[0], LANGUAGE, late[1]))

    async def seen(self, message_id: str) -> None:
        """Blue ticks and "typing...". Not worth an error."""
        try:
            await self._ask("POST", f"{self.settings.wa_phone_number_id}/messages",
                            json={"messaging_product": "whatsapp", **W.seen(message_id, typing=True)})
        except (WhatsAppError, httpx.HTTPError) as exc:
            log.info("WhatsApp: a message was not marked as read (%s)", type(exc).__name__)

    async def download(self, media_id: str) -> bytes:
        most = self.settings.max_upload_bytes
        about = await self._ask("GET", media_id, params={"phone_number_id": self.settings.wa_phone_number_id})
        if int(about.get("file_size") or 0) > most:
            raise TooBig
        data = b""
        async with self.http.stream("GET", about["url"]) as answer:
            answer.raise_for_status()
            async for part in answer.aiter_bytes():
                data += part
                if len(data) > most:
                    raise TooBig
        return data

    async def picture_id(self, image: bytes) -> str:
        """Uploads a picture of ours once and reuses it until Meta is about to forget it."""
        key = f"wa_picture:{self.settings.wa_phone_number_id}:{hashlib.sha256(image).hexdigest()[:16]}"
        media_id, _, until = (self.db.get_setting(key) or "").partition(" ")
        if media_id and time.time() < float(until):
            return media_id
        kind = "image/png" if image.startswith(b"\x89PNG") else "image/jpeg"
        answer = await self._ask("POST", f"{self.settings.wa_phone_number_id}/media", data={"messaging_product": "whatsapp", "type": kind},
                                 files={"file": ("picture", image, kind)})
        self.db.set_setting(key, f"{answer['id']} {time.time() + QR_DAYS * 86400:.0f}")
        return answer["id"]


@dataclass
class Customer:
    id: int
    username: str | None = None


class WhatsAppChat:
    """Looks like a Telegram chat to conversation.py. A reply that cannot be delivered is logged, not raised:
    raising would run the customer's message through the bot a second time."""

    def __init__(self, line: WhatsAppLine, person_id: int):
        self.line, self.id = line, person_id

    async def _try(self, content: dict) -> None:
        try:
            await self.line.post(self.id, content)
        except (WhatsAppError, httpx.HTTPError) as exc:
            log.warning("WhatsApp: a reply was not sent (%s)", exc if isinstance(exc, WhatsAppError) else type(exc).__name__)

    async def send_message(self, text: str, parse_mode: str | None = None, reply_markup: Any = None) -> None:
        await self._try(shape(W.plain(text) if parse_mode else text, reply_markup))

    async def send_photo(self, image: bytes, caption: str = "", parse_mode: str | None = None) -> None:
        try:
            media_id = await self.line.picture_id(image)
        except (WhatsAppError, httpx.HTTPError) as exc:
            log.warning("WhatsApp: a picture was not uploaded (%s)", type(exc).__name__)
            return
        await self._try(W.picture(media_id, W.plain(caption) if parse_mode else caption))

    async def send_action(self, action: str) -> None:
        """"typing..." is already on since the message was marked as read."""


class Inbox:
    """Saves what Meta sends, then answers it: one message at a time per customer, all customers at once."""

    def __init__(self, deps: C.BotDeps, line: WhatsAppLine):
        self.deps, self.line = deps, line
        self.busy: dict[int | str, asyncio.Task] = {}

    # --- saving

    def save(self, events: list[W.Event]) -> None:
        with self.deps.db.transaction() as conn:
            conn.execute("DELETE FROM wa_inbox WHERE done_at < ?", ((utcnow() - timedelta(days=8)).isoformat(timespec="seconds"),))
            for event in events:
                if conn.execute("SELECT 1 FROM wa_inbox WHERE key = ?", (event.key,)).fetchone():
                    continue  # Meta repeats itself for up to seven days
                quiet = event.type in ("system", "reaction")
                conn.execute("INSERT INTO wa_inbox(key, person, event, created_at, done_at) VALUES (?, ?, ?, ?, ?)",
                             (event.key, _person_id(conn, event), "" if quiet else json.dumps(asdict(event), ensure_ascii=False),
                              now_iso(), now_iso() if quiet else None))

    # --- answering

    async def wake(self) -> None:
        """Starts on everything that waits. Also called every minute and after a restart."""
        for row in self.deps.db.all("SELECT DISTINCT person FROM wa_inbox WHERE done_at IS NULL"):
            self._start(row["person"], self._drain(row["person"]))

    def _start(self, key: int | str, work) -> None:
        if key in self.busy:
            work.close()
            return
        self.busy[key] = asyncio.create_task(work)
        self.busy[key].add_done_callback(lambda _: self.busy.pop(key, None))

    async def _drain(self, person_id: int) -> None:
        db = self.deps.db
        while row := db.one("SELECT rowid, * FROM wa_inbox WHERE person = ? AND done_at IS NULL ORDER BY rowid LIMIT 1", (person_id,)):
            with db.transaction() as conn:  # counted before the work, so a message that kills the program is not tried for ever
                conn.execute("UPDATE wa_inbox SET tries = tries + 1 WHERE key = ?", (row["key"],))
            event = W.Event(**json.loads(row["event"]))
            try:
                if row["tries"] < MAX_TRIES:
                    await self.answer(person_id, event)
            except Exception:  # noqa: BLE001 - one bad message must not stop the others
                log.exception("WhatsApp: a message was not handled (try %s)", row["tries"] + 1)
                if row["tries"] + 1 < MAX_TRIES:
                    return  # again within a minute
                if event.media_id:
                    await WhatsAppChat(self.line, person_id).send_message(M.INVALID_IMAGE)
            with db.transaction() as conn:
                conn.execute("UPDATE wa_inbox SET done_at = ?, event = '' WHERE key = ?", (now_iso(), row["key"]))

    async def answer(self, person_id: int, event: W.Event) -> None:
        deps, user, chat = self.deps, Customer(person_id), WhatsAppChat(self.line, person_id)
        await self.line.seen(event.id)
        code = CODE.search(event.text) if event.type == "text" else None
        if code and ("كود" in event.text or deps.db.one("SELECT 1 FROM orders WHERE start_token = ?", (code[0],))):
            await C.on_start(deps, user, chat, code[0])
        elif event.button:
            await C.on_button(deps, user, chat, event.button)
        elif event.type == "text":
            await C.on_text(deps, user, chat, event.text)
        elif event.media_id and event.mime.startswith("image/") and event.type in ("image", "document"):
            try:
                await C.on_picture(deps, user, chat, lambda: self.line.download(event.media_id))
            except TooBig:
                await C.refuse_file(deps, chat)
        elif event.media_id:
            await C.refuse_file(deps, chat)
        else:
            await C.on_anything_else(deps, user, chat)

    # --- what became of our own messages

    def note_failures(self, events: list[W.Event]) -> None:
        for event in events:
            if event.status == "failed":
                self._start(event.key, self._note_failure(event))

    async def _note_failure(self, event: W.Event) -> None:
        """The news can arrive before the notifier has written down the message's id."""
        for _ in range(5):
            with self.deps.db.transaction() as conn:
                row = conn.execute("SELECT id, order_id, chat_id FROM notifications WHERE telegram_message_id = ? AND status = 'sent'",
                                   (event.id,)).fetchone()
                if row:
                    error = f"WhatsApp {event.error}"
                    conn.execute("UPDATE notifications SET status = 'failed', last_error = ? WHERE id = ?", (error, row["id"]))
                    add_audit(conn, row["order_id"], "system", "notification_failed", notification_id=row["id"], error=error)
                    if event.error == 131047:  # by Meta's clock the 24 hours are over
                        conn.execute("UPDATE wa_people SET last_in = 0 WHERE id = ?", (row["chat_id"],))
                    return
            await asyncio.sleep(1)
        log.warning("WhatsApp: a reply was not delivered (%s)", event.error)

    async def close(self) -> None:
        for task in list(self.busy.values()):
            task.cancel()
        await asyncio.gather(*self.busy.values(), return_exceptions=True)
        await self.line.http.aclose()


def _person_id(conn: sqlite3.Connection, e: W.Event) -> int:
    """Our own number for the customer, the same for as long as they are the same person."""
    def find(user_id: str):
        return conn.execute("SELECT id FROM wa_people WHERE user_id = ?", (user_id,)).fetchone() if user_id else None

    old, row = find(e.previous_user_id), find(e.user_id)
    if old and row and old["id"] != row["id"]:  # they wrote from the new number before Meta told us about the change
        for table, column in (("telegram_bindings", "chat_id"), ("telegram_bindings", "telegram_user_id"), ("chat_messages", "telegram_user_id")):
            conn.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (row["id"], old["id"]))
        conn.execute("DELETE FROM telegram_customers WHERE telegram_user_id = ? AND active_order_id IS NULL", (row["id"],))
        conn.execute("UPDATE OR IGNORE telegram_customers SET telegram_user_id = ?, chat_id = ? WHERE telegram_user_id = ?", (row["id"], row["id"], old["id"]))
        conn.execute("DELETE FROM wa_people WHERE id = ?", (old["id"],))
    by_phone = f"phone:{e.phone}" if e.phone else ""
    row = row or old or find(by_phone)
    if row is None:
        row = {"id": conn.execute("SELECT COALESCE(MAX(id) + 1, ?) FROM wa_people", (FIRST_WHATSAPP_ID,)).fetchone()[0]}
        conn.execute("INSERT INTO wa_people(id, user_id) VALUES (?, ?)", (row["id"], e.user_id or by_phone))
    conn.execute("UPDATE wa_people SET user_id = CASE WHEN ? <> '' THEN ? ELSE user_id END, phone = CASE WHEN ? <> '' THEN ? ELSE phone END, "
                 "last_in = MAX(last_in, ?) WHERE id = ?",
                 (e.user_id, e.user_id, e.phone, e.phone, 0 if e.type == "system" else e.timestamp, row["id"]))
    return row["id"]


def order_link(settings: Settings, order: sqlite3.Row) -> str:
    """Opens the chat with the order's code already written, so the customer writes first and free replies are allowed."""
    return W.chat_link(settings.wa_number, f"أهلًا، عايز أكمّل طلبي {order['order_number']}\nكود الطلب: {order['start_token']}")


# --- the address Meta calls

def _inbox(request: Request) -> Inbox:
    inbox = getattr(request.app.state, "whatsapp", None)
    if inbox is None:
        raise HTTPException(404)
    return inbox


@router.get("/whatsapp/webhook")
async def first_check(request: Request):
    word = W.challenge(request.query_params, _inbox(request).line.settings.wa_verify_token)
    if word is None:
        raise HTTPException(403)
    return PlainTextResponse(word)


@router.post("/whatsapp/webhook")
async def receive(request: Request):
    inbox = _inbox(request)
    settings = inbox.line.settings
    raw = b""
    async for part in request.stream():
        raw += part
        if len(raw) > MAX_BYTES:
            raise HTTPException(413)
    if not W.from_meta(raw, request.headers.get("X-Hub-Signature-256"), settings.wa_app_secret):
        raise HTTPException(401)
    try:
        events = [e for e in W.read(json.loads(raw)) if e.phone_number_id == settings.wa_phone_number_id]
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(400) from None
    inbox.save([e for e in events if e.kind == "message" and (e.user_id or e.phone)])
    inbox.note_failures([e for e in events if e.kind == "status"])
    await inbox.wake()
    return Response(status_code=200)
