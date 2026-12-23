"""Automation API for n8n: order intake, reminders, expiry and staff alerts.

n8n decides *when* something runs; this app keeps the state and the rules, so a
repeated or overlapping call never sends a message or changes an order twice.
A screenshot alone never confirms an order: money has to be reported by the bank or the card gateway.
"""

from __future__ import annotations

import hmac
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from html import escape

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import messages_ar as M
from . import orders as O
from . import payments as P
from .config import CAIRO, Settings
from .dataset import check as check_dataset
from .db import Database, add_audit, now_iso, parse_iso, utcnow
from .matching import likely_orders, still_due
from .money import egp_to_piastres, format_egp
from .notifier import Notifier, UnavailableSender
from .proofs import recover_stuck
from .settlement import (NO_NUMBER, SmsNotUnderstood, SmsUnreadable, card_paid, parse_bank_sms, pay_button, record_transfer, settle,
                         tell_unreadable)
from .staff_chat import money_buttons, review_card
from .states import STATUS_LABELS_AR, InvalidTransition, OrderStatus, transition
from .web import chat_links

S = OrderStatus
SINCE_KEY = "automation_since"
MAX_SEND_ATTEMPTS = 3
TELEGRAM_OFF = {"skipped": "telegram_not_connected"}


def require_api_key(request: Request) -> None:
    configured = request.app.state.deps.settings.automation_api_key
    if not configured:
        raise HTTPException(503, "Automation is off: AUTOMATION_API_KEY is not set in .env")
    if not hmac.compare_digest(configured.encode(), request.headers.get("X-API-Key", "").encode()):
        raise HTTPException(401, "Invalid X-API-Key")


router = APIRouter(prefix="/api/automation", dependencies=[Depends(require_api_key)])


class ItemIn(BaseModel):
    sku: str
    quantity: int = Field(ge=1)


class OrderIn(BaseModel):
    external_id: str = Field(min_length=1, max_length=100)
    name: str
    phone: str
    address: str
    items: list[ItemIn] = Field(min_length=1)


def automation_since(db: Database) -> str:
    """When automation was first switched on. Older orders are never touched."""
    with db.transaction() as conn:
        conn.execute("INSERT OR IGNORE INTO demo_settings(key, value) VALUES (?, ?)", (SINCE_KEY, now_iso()))
        return conn.execute("SELECT value FROM demo_settings WHERE key = ?", (SINCE_KEY,)).fetchone()["value"]


def _cutoff(now: datetime, delta: timedelta) -> str:
    return (now - delta).isoformat(timespec="seconds")


async def _send_once(db: Database, notifier: Notifier, order_id: int | None, chat_id: int, kind: str, text: str,
                     dedupe_key: str, reply_markup=None) -> str | None:
    """Send, or retry an earlier failed send. None when there is nothing left to do."""
    row = db.one("SELECT id, status, attempts FROM notifications WHERE dedupe_key = ?", (dedupe_key,))
    if row is None:
        return (await notifier.notify(order_id, chat_id, kind, text, dedupe_key=dedupe_key, reply_markup=reply_markup)).status
    if row["status"] == "failed" and row["attempts"] < MAX_SEND_ATTEMPTS:
        return (await notifier.retry(row["id"], reply_markup)).status
    return None


def _due(db: Database, order: sqlite3.Row) -> int:
    with db.connect() as conn:
        return still_due(conn, order)


async def run_reminders(db: Database, settings: Settings, notifier: Notifier, now: datetime | None = None) -> dict:
    """One reminder per order that has waited REMINDER_MINUTES for a screenshot."""
    if isinstance(notifier.sender, UnavailableSender):
        return dict(TELEGRAM_OFF)
    rows = db.all(
        "SELECT o.*, b.chat_id FROM orders o JOIN telegram_bindings b ON b.order_id = o.id "
        "WHERE o.status = ? AND o.created_at >= ? AND o.updated_at <= ? ORDER BY o.id",
        (str(S.AWAITING_PROOF), automation_since(db),
         _cutoff(now or utcnow(), timedelta(minutes=settings.reminder_minutes))))
    result: dict = {"sent": [], "failed": []}
    for o in rows:
        due, button = _due(db, o), None
        if settings.kashier_on:
            text = M.PAY_REMINDER.format(order_number=o["order_number"], next=escape(P.status_line(db, settings, o)))
        else:
            words, button = M.PART_REMINDER if due < o["deposit_piastres"] else M.REMINDER, pay_button(settings)
            text = words.format(order_number=o["order_number"], deposit=format_egp(due), due=format_egp(due),
                                received=format_egp(o["deposit_piastres"] - due), recipient=escape(settings.recipient_display)) + M.demo_note(settings)
        status = await _send_once(db, notifier, o["id"], o["chat_id"], "proof_reminder", text, f"reminder:{o['id']}", button)
        if status in result:
            result[status].append(o["order_number"])
    return result


async def run_expiry(db: Database, settings: Settings, notifier: Notifier, now: datetime | None = None) -> dict:
    """Cancel orders with no screenshot after EXPIRY_HOURS.

    An order that ever received a screenshot is left for staff: the customer may have paid.
    """
    if isinstance(notifier.sender, UnavailableSender):
        return dict(TELEGRAM_OFF)
    since = automation_since(db)
    cutoff = _cutoff(now or utcnow(), timedelta(hours=settings.expiry_hours))
    cancelled = []
    with db.transaction() as conn:
        rows = conn.execute(
            "SELECT o.id, o.order_number FROM orders o WHERE o.status IN (?, ?) AND o.created_at >= ? AND o.updated_at <= ? "
            "AND NOT EXISTS (SELECT 1 FROM payment_proofs p WHERE p.order_id = o.id) "
            "AND NOT EXISTS (SELECT 1 FROM received_transfers t WHERE t.order_id = o.id) "
            "AND NOT EXISTS (SELECT 1 FROM payment_requests r WHERE r.order_id = o.id AND r.status != 'failed') ORDER BY o.id",
            (str(S.AWAITING_CUSTOMER_START), str(S.AWAITING_PROOF), since, cutoff)).fetchall()
        maybe_paid = {o["id"] for t in conn.execute("SELECT * FROM received_transfers WHERE order_id IS NULL AND created_at >= ?", (since,))
                      for o in likely_orders(conn, t, settings)}
        for o in rows:
            if o["id"] in maybe_paid:
                continue  # staff were told about this money and may still place it
            try:
                transition(conn, o["id"], S.CANCELLED, extra_sets={"cancelled_at": now_iso()})
            except InvalidTransition:
                continue
            add_audit(conn, o["id"], "system", "order_expired", hours=settings.expiry_hours)
            cancelled.append(o)
    for o in cancelled:
        binding = O.get_binding(db, o["id"])
        if binding:
            await _send_once(db, notifier, o["id"], binding["chat_id"], "order_expired",
                             M.EXPIRED.format(order_number=o["order_number"]), f"expired:{o['id']}")
    return {"cancelled": [o["order_number"] for o in cancelled]}


async def _report_unplaced_money(db: Database, settings: Settings, notifier: Notifier, since: str, deadline: str, result: dict) -> None:
    """Money arrived and no order could take it. The one likely order goes to staff, so they can confirm it."""
    for t in db.all("SELECT * FROM received_transfers WHERE order_id IS NULL AND created_at >= ? AND created_at <= ? ORDER BY id",
                    (since, deadline)):
        with db.transaction() as conn:
            orders = likely_orders(conn, t, settings)
            with_proof = [o for o in orders if o["has_proof"]]
            if len(with_proof) == 1 and with_proof[0]["status"] == S.AWAITING_PROOF:
                for step in (S.PROCESSING_PROOF, S.NEEDS_REVIEW):
                    transition(conn, with_proof[0]["id"], step)
                add_audit(conn, with_proof[0]["id"], "system", "money_needs_review", transfer_id=t["id"])
        if not orders:
            continue
        lines = "\n".join(f"• <b>{o['order_number']}</b> {escape(o['customer_name'])}، {STATUS_LABELS_AR[o['status']]}\n"
                          f"{escape(f'{settings.base_url}/admin/orders/{o["id"]}')}" for o in orders[-5:])
        text = M.MONEY_WITHOUT_ORDER.format(amount=format_egp(t["amount_piastres"]), orders=lines, payer=escape(t["sender_name"]) or "البنك ما كتبش الاسم",
                                            time=parse_iso(t["received_at"]).astimezone(CAIRO).strftime("%H:%M"))
        status = await _send_once(db, notifier, orders[-1]["id"], settings.staff_chat_id, "staff_alert", text, f"money_unplaced:{t['id']}",
                                  money_buttons(t["id"], orders[-5:]))
        if status in result:
            result[status].append(orders[-1]["order_number"])


async def _report_silent_bank(db: Database, settings: Settings, notifier: Notifier, waiting: list[sqlite3.Row], now: datetime | None) -> None:
    """Several good pictures and no word from the bank since: more likely a phone that is off than several liars."""
    last = db.one("SELECT MAX(created_at) AS at FROM received_transfers")["at"] or ""
    count = len({(O.get_binding(db, o["id"]) or {"chat_id": 0})["chat_id"] for o in waiting if o["proof_at"] > last})
    if count >= 2:
        day = (now or utcnow()).astimezone(CAIRO).date()
        await _send_once(db, notifier, None, settings.staff_chat_id, "staff_alert", M.BANK_SILENT.format(count=count), f"bank_silent:{day}")


def _counted_money(db: Database, since: str) -> str:
    """The transfers behind the last day's orders, to compare with the bank's own list. This is what finds a forged bank message."""
    rows = db.all("SELECT t.*, o.order_number FROM received_transfers t JOIN orders o ON o.id = t.order_id "
                  "WHERE t.created_at >= ? AND t.reference_norm NOT LIKE 'CARD:%' ORDER BY t.id", (since,))
    if not rows:
        return ""
    lines = [f"{parse_iso(t['received_at']).astimezone(CAIRO):%H:%M}  {format_egp(t['amount_piastres'])}  "
             + ("" if t["reference_norm"].startswith(NO_NUMBER) else f"…{t['reference_norm'][-4:]}  ") + t["order_number"] for t in rows[-25:]]
    return M.DIGEST_MONEY.format(total=format_egp(sum(t["amount_piastres"] for t in rows)), count=len(rows), lines="\n".join(lines))


async def run_digest(db: Database, settings: Settings, notifier: Notifier, now: datetime | None = None) -> dict:
    """Twice a day: what sold, and every open decision with its buttons, so staff can clear them in one go."""
    if isinstance(notifier.sender, UnavailableSender):
        return dict(TELEGRAM_OFF)
    if not settings.staff_chat_id:
        return {"skipped": "staff_chat_id_not_set"}
    local = (now or utcnow()).astimezone(CAIRO)
    today = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat(timespec="seconds")
    confirmed = db.all("SELECT actor FROM audit_events WHERE event_type = 'payment_confirmed' AND created_at >= ?", (today,))
    waiting = db.all("SELECT o.*, (SELECT p.overall_result FROM payment_proofs p WHERE p.order_id = o.id ORDER BY p.id DESC LIMIT 1) AS result "
                     "FROM orders o WHERE o.status = ? ORDER BY o.updated_at", (str(S.NEEDS_REVIEW),))
    with db.connect() as conn:
        unplaced = sum(bool(likely_orders(conn, t, settings)) for t in conn.execute(
            "SELECT * FROM received_transfers WHERE order_id IS NULL AND created_at >= ?", (_cutoff(now or utcnow(), timedelta(days=2)),)).fetchall())
    if not (confirmed or waiting or unplaced):
        return {"sent": False, "waiting": 0}
    key = f"digest:{local:%Y-%m-%d-%H}"
    await _send_once(db, notifier, None, settings.staff_chat_id, "digest", M.DIGEST.format(
        shop=escape(settings.shop.name), confirmed=len(confirmed), automatic=sum(e["actor"] == "system" for e in confirmed),
        waiting=len(waiting), unplaced=unplaced) + _counted_money(db, _cutoff(now or utcnow(), timedelta(days=1))), key)
    for o in waiting[:10]:
        reason = "not_received" if o["result"] == "match" and settings.auto_confirm else o["result"] or "uncertain"
        text, buttons = review_card(settings, o, reason, _due(db, o))
        await _send_once(db, notifier, o["id"], settings.staff_chat_id, "digest", text, f"{key}:{o['id']}", buttons)
    return {"sent": True, "waiting": len(waiting), "confirmed_today": len(confirmed), "unplaced": unplaced}


DIGEST_HOURS = (12, 20)  # the same as n8n workflow 6


async def run_everything(db: Database, settings: Settings, notifier: Notifier, now: datetime | None = None) -> None:
    """What n8n asks for every few minutes. The app does it itself when n8n is silent or not used."""
    await settle(db, settings, notifier)
    now = now or utcnow()
    await run_staff_alerts(db, settings, notifier, now)
    await run_expiry(db, settings, notifier, now)
    await run_reminders(db, settings, notifier, now)
    if now.astimezone(CAIRO).hour in DIGEST_HOURS:
        await run_digest(db, settings, notifier, now)  # once per hour at most
    if settings.n8n_used and settings.staff_chat_id and not isinstance(notifier.sender, UnavailableSender):
        await _send_once(db, notifier, None, settings.staff_chat_id, "staff_alert", M.N8N_SILENT, f"n8n_silent:{now.astimezone(CAIRO).date()}")


async def run_staff_alerts(db: Database, settings: Settings, notifier: Notifier, now: datetime | None = None) -> dict:
    """Tell staff about each new screenshot to review, and about customers who stalled after sending one."""
    if isinstance(notifier.sender, UnavailableSender):
        return dict(TELEGRAM_OFF)
    if not settings.staff_chat_id:
        return {"skipped": "staff_chat_id_not_set"}
    since = automation_since(db)
    latest = ("SELECT o.*, p.id AS proof_id, p.overall_result, p.created_at AS proof_at FROM orders o JOIN payment_proofs p ON p.id = "
              "(SELECT MAX(id) FROM payment_proofs WHERE order_id = o.id) WHERE o.status = ? AND o.created_at >= ? ")
    result: dict = {"sent": [], "failed": []}
    due = []
    money_deadline = _cutoff(now or utcnow(), timedelta(minutes=settings.wait_for_money_minutes))
    recover_stuck(db, now)
    if settings.auto_confirm:
        await _report_unplaced_money(db, settings, notifier, since, money_deadline, result)
    for o in db.all(latest + "ORDER BY o.id", (str(S.NEEDS_REVIEW), since)):
        reason = "staff_contact" if o["failed_attempts"] >= settings.max_failed_attempts else (o["overall_result"] or "uncertain")
        if reason == "match" and settings.auto_confirm:
            if o["proof_at"] > money_deadline:
                continue  # give the bank message time to arrive
            reason = "not_received"
        if db.one("SELECT 1 FROM notifications WHERE order_id = ? AND dedupe_key LIKE 'money_unplaced:%' AND created_at >= ?",
                  (o["id"], o["proof_at"])):
            continue  # staff already have the more useful message about this order's money
        due.append((o, reason, f"staff_review:{o['proof_id']}"))
    if settings.auto_confirm:
        await _report_silent_bank(db, settings, notifier, [o for o, reason, _ in due if reason == "not_received"], now)
    late = _cutoff(now or utcnow(), timedelta(minutes=settings.staff_remind_minutes))
    for o, reason, _ in list(due):
        if o["proof_at"] <= late:  # nobody decided yet
            due.append((o, reason, f"staff_review_again:{o['id']}"))
            binding = O.get_binding(db, o["id"])
            if binding:
                await _send_once(db, notifier, o["id"], binding["chat_id"], "still_reviewing",
                                 M.STILL_REVIEWING.format(order_number=o["order_number"]), f"still_reviewing:{o['id']}")
    due += [(o, "stalled", f"staff_stalled:{o['proof_id']}")
            for o in db.all(latest + "AND o.updated_at <= ? ORDER BY o.id",
                            (str(S.AWAITING_PROOF), since,
                             _cutoff(now or utcnow(), timedelta(hours=settings.expiry_hours))))]
    for o, reason, key in due:
        text, buttons = review_card(settings, o, reason, _due(db, o))
        status = await _send_once(db, notifier, o["id"], settings.staff_chat_id, "staff_alert", text, key, buttons if reason != "stalled" else None)
        if status in result:
            result[status].append(o["order_number"])
    return result


@router.post("/orders")
async def intake(request: Request, body: OrderIn):
    d = request.app.state.deps
    automation_since(d.db)
    quantities: dict[str, int] = {}
    for item in body.items:
        quantities[item.sku] = quantities.get(item.sku, 0) + item.quantity
    unknown = sorted(set(quantities) - set(d.settings.shop.by_sku))
    if unknown:  # never drop a product silently: the total would be wrong
        raise HTTPException(422, {"errors": {"products": f"Unknown SKU: {', '.join(unknown)}"}})
    duplicate = False
    try:
        order = O.create_order(d.db, d.settings, body.name, body.phone, body.address, quantities,
                               external_id=body.external_id)
    except O.ValidationFailed as exc:
        raise HTTPException(422, {"errors": exc.errors}) from exc
    except O.DuplicateOrder as exc:
        order, duplicate = exc.order, True
    return {
        "order_number": order["order_number"],
        "status": order["status"],
        "duplicate": duplicate,
        "total_egp": order["total_piastres"] / 100,
        "deposit_egp": order["deposit_piastres"] / 100,
        **chat_links(request, order),
        "order_page": f"{d.settings.base_url}/order/{order['view_token']}",
    }


@router.post("/reminders")
async def reminders(request: Request):
    d = request.app.state.deps
    return await run_reminders(d.db, d.settings, d.notifier)


@router.post("/expiry")
async def expiry(request: Request):
    d = request.app.state.deps
    return await run_expiry(d.db, d.settings, d.notifier)


@router.post("/staff-alerts")
async def staff_alerts(request: Request):
    d = request.app.state.deps
    request.app.state.n8n_seen = time.monotonic()
    await settle(d.db, d.settings, d.notifier)  # catches anything missed while the app was closed
    return await run_staff_alerts(d.db, d.settings, d.notifier)


@router.post("/digest")
async def digest(request: Request):
    d = request.app.state.deps
    return await run_digest(d.db, d.settings, d.notifier)


class SmsIn(BaseModel):
    text: str = Field(min_length=10, max_length=1000)


class CardIn(BaseModel):
    order_number: str
    gateway_reference: str = Field(min_length=4, max_length=100)
    amount_egp: float = Field(gt=0)
    status: str


@router.post("/bank-sms")
async def bank_sms(request: Request, body: SmsIn):
    """An incoming-transfer message from the bank. Confirms the order it pays for."""
    d = request.app.state.deps
    try:
        transfer = parse_bank_sms(body.text)
    except SmsNotUnderstood as exc:
        if isinstance(exc, SmsUnreadable):
            await tell_unreadable(d.settings, d.notifier)
        return {"result": "ignored", "reason": str(exc), "confirmed_orders": []}
    new = record_transfer(d.db, **transfer)
    confirmed = await settle(d.db, d.settings, d.notifier)
    return {"result": "confirmed" if confirmed else "waiting_for_screenshot" if new else "already_recorded",
            "amount_egp": transfer["amount_piastres"] / 100, "reference": transfer["reference"], "confirmed_orders": confirmed}


@router.post("/card-payment")
async def card_payment(request: Request, body: CardIn):
    d = request.app.state.deps
    if body.status != "paid":
        return {"result": "not_paid", "order_number": body.order_number}
    return {"order_number": body.order_number, "result": await card_paid(
        d.db, d.notifier, order_number=body.order_number, gateway_reference=body.gateway_reference,
        amount_piastres=egp_to_piastres(body.amount_egp))}


@router.post("/dataset-check")
async def dataset_check(request: Request):
    """The synthetic dataset through the live code, in a temporary database."""
    return await check_dataset(request.app.state.deps.settings)
