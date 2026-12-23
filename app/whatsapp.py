"""WhatsApp Cloud API without a library: check, read and build messages. No network, no storage.

Checked against Meta's documentation on 23 Dec 2026 (examples there use Graph v27.0).
Meta's own limits are enforced here because Meta refuses the whole message with a vague error.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import unescape
from urllib.parse import quote

SERVICE_WINDOW = timedelta(hours=24)
_ORDER = ["sent", "delivered", "read", "played", "failed"]


# --- is it really Meta?

def from_meta(raw: bytes, header: str | None, app_secret: str) -> bool:
    """X-Hub-Signature-256 over the exact bytes received, before any JSON parsing."""
    if not app_secret or not header:
        return False
    expected = "sha256=" + hmac.new(app_secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header.encode())


def challenge(query, verify_token: str) -> str | None:
    """Answer 200 with this text alone; answer 403 when it is None."""
    if query.get("hub.mode") == "subscribe" and verify_token and \
            hmac.compare_digest(query.get("hub.verify_token", "").encode(), verify_token.encode()):
        return query.get("hub.challenge")
    return None


# --- reading

@dataclass(frozen=True)
class Event:
    kind: str                   # message | status
    key: str                    # save with a unique index; seen before = already handled
    id: str
    phone_number_id: str        # the shop's number: reply from this one
    user_id: str = ""           # the lasting identity of the customer (BSUID)
    phone: str = ""             # empty when the customer hides it
    name: str = ""
    timestamp: int = 0
    type: str = ""
    text: str = ""
    button: str = ""
    media_id: str = ""          # valid for 7 days, its address for 5 minutes
    mime: str = ""
    shared_phone: str = ""      # given through the "share my number" button
    previous_user_id: str = ""  # the customer changed number: join the two
    status: str = ""
    error: int = 0


def read(payload) -> list[Event]:
    if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
        return []
    events = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") == "messages":
                value = change.get("value") or {}
                number = (value.get("metadata") or {}).get("phone_number_id", "")
                events += [_message(m, value.get("contacts") or [], number) for m in value.get("messages") or []]
                events += [_status(s, number) for s in value.get("statuses") or []]
    return events


def _message(m: dict, contacts: list, number: str) -> Event:
    kind = m.get("type", "")
    part = m.get(kind) if isinstance(m.get(kind), dict) else {}
    user_id, phone = m.get("from_user_id", ""), m.get("from", "")
    who = next((c for c in contacts if (user_id and c.get("user_id") == user_id) or (phone and c.get("wa_id") == phone)), {})
    if kind == "system":
        user_id, phone = part.get("user_id", user_id), part.get("wa_id", "")
    return Event("message", f"message:{m.get('id', '')}", m.get("id", ""), number,
                 user_id=user_id or who.get("user_id", ""), phone=phone or who.get("wa_id", ""),
                 name=(who.get("profile") or {}).get("name", ""), timestamp=int(m.get("timestamp") or 0), type=kind,
                 text=part.get("body") or part.get("caption") or part.get("text") or "",
                 button=part.get("payload") or (part.get("button_reply") or part.get("list_reply") or {}).get("id", ""),
                 media_id=part.get("id", "") if part.get("mime_type") else "", mime=part.get("mime_type", ""),
                 shared_phone=_shared_phone(m), previous_user_id=part.get("previous_user_id", ""))


def _shared_phone(m: dict) -> str:
    """Anyone can forward somebody else's contact card, so only the button counts."""
    for card in m.get("contacts") or []:
        if card.get("origin") == "contact_request":
            return next((p["wa_id"] for p in card.get("phones") or [] if p.get("wa_id")), "")
    return ""


def _status(s: dict, number: str) -> Event:
    status = s.get("status", "")
    return Event("status", f"status:{s.get('id', '')}:{status}", s.get("id", ""), number,
                 user_id=s.get("recipient_user_id", ""), phone=s.get("recipient_id", ""), timestamp=int(s.get("timestamp") or 0),
                 status=status, error=next((e.get("code", 0) for e in s.get("errors") or []), 0))


def further(old: str | None, new: str) -> str:
    """Statuses arrive out of order; keep the furthest. A failure stays."""
    if old not in _ORDER:
        return new
    return max(old, new, key=lambda s: _ORDER.index(s) if s in _ORDER else -1)


def can_write_freely(last_message_from_customer: datetime | None, now: datetime) -> bool:
    return last_message_from_customer is not None and now - last_message_from_customer < SERVICE_WINDOW


# --- writing: {"messaging_product": "whatsapp", **address(...), **text(...)}

def address(user_id: str, phone: str) -> dict:
    """`to` takes a phone and nothing else; a hidden customer is reached through `recipient`."""
    if phone:
        if not phone.lstrip("+").isdigit():
            raise ValueError("not a phone number")
        return {"to": phone}
    if user_id:
        return {"recipient": user_id}
    raise ValueError("nobody to write to")


def plain(html: str) -> str:
    """The bot's Telegram HTML as WhatsApp text."""
    def mark(sign):
        def lines(found):
            return "\n".join(re.sub(r"^(\s*)(.*?)(\s*)$", rf"\1{sign}\2{sign}\3", line) if line.strip() else line
                             for line in found[1].split("\n"))
        return lines
    html = re.sub(r"<b>(.*?)</b>", mark("*"), html, flags=re.S)
    html = re.sub(r"<i>(.*?)</i>", mark("_"), html, flags=re.S)
    return unescape(re.sub(r"</?[a-z][^>]*>", "", html))


def _fits(what: str, value: str, most: int) -> str:
    if not value.strip():
        raise ValueError(f"{what} is empty")
    if len(value) > most:
        raise ValueError(f"{what} is {len(value)} characters, WhatsApp takes {most}")
    return value


def text(body: str, preview: bool = False) -> dict:
    return {"type": "text", "text": {"body": _fits("text", body, 4096), "preview_url": preview}}


def _interactive(kind: str, body: str, action: dict, most: int = 1024) -> dict:
    return {"type": "interactive", "interactive": {"type": kind, "body": {"text": _fits("text", body, most)}, "action": action}}


def buttons(body: str, choices: list[tuple[str, str]]) -> dict:
    """[(id, title)]: one to three, titles up to 20 characters and all different."""
    if not 1 <= len(choices) <= 3 or len({title for _, title in choices}) != len(choices):
        raise ValueError("one to three buttons with different titles")
    return _interactive("button", body, {"buttons": [
        {"type": "reply", "reply": {"id": _fits("button id", i, 256), "title": _fits("button title", t, 20)}} for i, t in choices]})


def menu(body: str, open_title: str, rows: list[tuple[str, str, str]], section: str = "اختار") -> dict:
    """[(id, title, description)]: up to ten rows. Meta wants a title on the section too."""
    if not 1 <= len(rows) <= 10:
        raise ValueError("one to ten rows")
    return _interactive("list", body, {"button": _fits("menu title", open_title, 20), "sections": [{"title": _fits("section title", section, 24), "rows": [
        {"id": _fits("row id", i, 200), "title": _fits("row title", t, 24)} | ({"description": _fits("description", d, 72)} if d else {})
        for i, t, d in rows]}]}, most=4096)


def link_button(body: str, title: str, url: str) -> dict:
    """One link. It cannot be in the same message as reply buttons."""
    return _interactive("cta_url", body, {"name": "cta_url", "parameters": {"display_text": _fits("button title", title, 20), "url": url}})


def ask_for_phone(body: str) -> dict:
    return _interactive("request_contact_info", body, {"name": "request_contact_info"})


def picture(media_id: str, caption: str = "") -> dict:
    """Upload once with POST /PHONE_NUMBER_ID/media; the id lasts 30 days."""
    return {"type": "image", "image": {"id": media_id} | ({"caption": _fits("caption", caption, 1024)} if caption else {})}


def template(name: str, language: str, values: list[str] = ()) -> dict:
    """The only thing allowed once 24 hours passed since the customer wrote."""
    for value in values:
        if re.search(r"[\n\t]| {5}", _fits("value", value, 1024)):
            raise ValueError("a template value cannot hold new lines, tabs or long gaps")
    body = {"name": name, "language": {"code": language}}
    if values:
        body["components"] = [{"type": "body", "parameters": [{"type": "text", "text": v} for v in values]}]
    return {"type": "template", "template": body}


def seen(message_id: str, typing: bool = False) -> dict:
    """Blue ticks, and "typing..." until the reply (25 seconds at most). Send without an address."""
    return {"status": "read", "message_id": message_id} | ({"typing_indicator": {"type": "text"}} if typing else {})


def chat_link(phone: str, words: str) -> str:
    """The shop's page opens the chat with the order code already typed."""
    return f"https://wa.me/{re.sub(r'[^0-9]', '', phone)}?text={quote(words, safe='')}"
