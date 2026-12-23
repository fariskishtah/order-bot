"""Bank messages from the shop's phone: SMS -> HTTPS request -> this server.

Android runs the open-source "SMS to URL Forwarder", which signs each request with the key. An iPhone runs a Shortcuts
automation, which cannot sign, so it sends the key itself. The key only lets a phone report bank messages, nothing else.
Message text is never logged.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import datetime, timedelta

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request

from .bank_inbox import read_message
from .config import CAIRO
from .db import utcnow
from .settlement import SmsNotUnderstood, SmsUnreadable, record_transfer, settle, tell_unreadable

log = logging.getLogger("order_assistant.phone_bank")
router = APIRouter()
MAX_BYTES = 16 * 1024


def _arrived(body: dict) -> datetime | None:
    """When the phone got the message, in its own milliseconds. A message that is sent again keeps the same stamp."""
    try:
        at = datetime.fromtimestamp(int(body.get("receivedStamp")) / 1000, CAIRO)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return at if abs(at - utcnow()) < timedelta(days=30) else None  # a phone with a wrong clock says nothing


def _from_our_iphone(request: Request, key: str) -> bool:
    return hmac.compare_digest(key.encode(), request.headers.get("X-Phone-Key", "").encode())


@router.get("/phone/check")
def check_phone(request: Request):
    key = request.app.state.deps.settings.bank_phone_key
    if not key:
        raise HTTPException(404)
    if not _from_our_iphone(request, key):
        raise HTTPException(401)
    return {"result": "ok"}


@router.post("/phone/bank-sms")
async def bank_sms(request: Request, later: BackgroundTasks):
    d = request.app.state.deps
    key = d.settings.bank_phone_key
    if not key:
        raise HTTPException(404)
    raw = b""
    async for part in request.stream():
        raw += part
        if len(raw) > MAX_BYTES:
            raise HTTPException(413)
    expected = hmac.new(key.encode(), raw, hashlib.sha256).hexdigest()
    iphone = _from_our_iphone(request, key)
    if not iphone and not hmac.compare_digest(expected.encode(), request.headers.get("X-Signature", "").encode()):
        raise HTTPException(401)
    try:
        body = json.loads(raw)
        sender, text = body["from"], body["text"]
        if not (isinstance(sender, str) and isinstance(text, str)):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise HTTPException(400) from None
    try:
        transfer = read_message(sender, text, d.settings, _arrived(body) or (utcnow() if iphone else None))
    except SmsNotUnderstood as exc:
        log.warning("A message from the shop's phone was ignored (%s)", exc)
        if isinstance(exc, SmsUnreadable):
            later.add_task(tell_unreadable, d.settings, d.notifier)
        return {"result": "ignored"}  # 200, or the phone would keep sending it
    new = record_transfer(d.db, **transfer)
    later.add_task(settle, d.db, d.settings, d.notifier)  # also on a resend, in case the first try stopped half-way
    return {"result": "recorded" if new else "already_recorded"}
