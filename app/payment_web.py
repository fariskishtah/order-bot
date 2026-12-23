"""Web side of the Kashier payments: the public webhook, and the practice page that plays the customer's InstaPay."""

from __future__ import annotations

import json
import secrets

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from . import kashier as K
from . import orders as O
from . import payments as P
from .security import require_admin, verify_csrf
from .web import _flash, _render

router = APIRouter()
MAX_EVENT_BYTES = 64 * 1024


@router.post("/webhooks/kashier")
async def webhook(request: Request, later: BackgroundTasks):
    d = request.app.state.deps
    if not d.settings.kashier_on:
        raise HTTPException(404)
    raw = b""
    async for part in request.stream():
        raw += part
        if len(raw) > MAX_EVENT_BYTES:
            raise HTTPException(413)
    try:
        result = P.receive_event(d.db, d.settings, raw, request.headers.get("x-kashier-signature", ""))
    except P.BadSignature:
        raise HTTPException(401) from None
    later.add_task(P.tell, d.db, d.settings, d.notifier, result)  # Kashier wants its answer first
    return Response(status_code=409 if result.outcome == "duplicate" else 200)


@router.post("/admin/payment-requests/{request_id}/close")
async def close_request(request: Request, request_id: int, csrf: str = Form(""), checked: str = Form("")):
    require_admin(request)
    verify_csrf(request, csrf)
    d = request.app.state.deps
    row = d.db.one("SELECT order_id FROM payment_requests WHERE id = ?", (request_id,))
    if row is None:
        raise HTTPException(404)
    try:
        if checked != "yes":
            raise O.ActionRejected("راجع الطلب عند Kashier الأول وعلّم على الخانة.")
        P.staff_close_request(d.db, request_id, "admin")
        _flash(request, "اتقفل طلب الدفع. العميل يقدر يبعت عنوانه تاني.")
    except O.ActionRejected as exc:
        _flash(request, str(exc), "error")
    return RedirectResponse(f"/admin/orders/{row['order_id']}", status_code=303)


def _practice_only(request: Request):
    d = request.app.state.deps
    if d.settings.kashier_mode != "simulation" or not d.settings.shop.demo:
        raise HTTPException(404)
    require_admin(request)
    return d


@router.get("/demo/instapay", response_class=HTMLResponse)
async def practice_page(request: Request):
    d = _practice_only(request)
    return _render(request, "practice_instapay.html", requests=d.db.all(
        "SELECT r.*, o.order_number FROM payment_requests r JOIN orders o ON o.id = r.order_id ORDER BY r.id DESC LIMIT 20"))


@router.post("/demo/instapay/{request_id}")
async def practice_answer(request: Request, request_id: int, csrf: str = Form(""), answer: str = Form("")):
    d = _practice_only(request)
    verify_csrf(request, csrf)
    row = d.db.one("SELECT * FROM payment_requests WHERE id = ?", (request_id,))
    if row is None or answer not in ("approve", "decline"):
        raise HTTPException(404)
    paid = answer == "approve"
    data = {"merchantOrderId": row["reference"], "amount": row["amount_piastres"] / 100, "currency": "EGP", "method": "instapay",
            "status": "SUCCESS" if paid else "FAILURE", "transactionResponseCode": "00" if paid else "20201",
            "transactionId": "PRACTICE-" + secrets.token_hex(6)}
    data["signatureKeys"] = sorted(data)
    # Signed and checked exactly like a real event.
    result = P.receive_event(d.db, d.settings, json.dumps({"event": "pay", "data": data}).encode(), K.sign_event(data, d.settings.kashier_api_key))
    await P.tell(d.db, d.settings, d.notifier, result)
    _flash(request, "اتبعت الرد للنظام.")
    return RedirectResponse("/demo/instapay", status_code=303)
