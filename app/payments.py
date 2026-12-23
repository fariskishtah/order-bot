"""InstaPay request-to-pay: ask the customer's InstaPay for the deposit, and confirm when Kashier says it was paid.

- An order is confirmed only by a signed event (or Kashier's own record) of a full, approved payment of our request.
- Kashier's "SUCCESS" to *sending* a request only means that it was sent. It never confirms anything.
- Money that does not fit (wrong amount, cancelled order, second payment) goes to a person.
"""

from __future__ import annotations

import json
import hmac
import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx

from . import kashier as K
from . import messages_ar as M
from . import orders as O
from .config import Settings
from .db import Database, add_audit, now_iso, parse_iso, utcnow
from .money import egp_to_piastres, format_egp
from .notifier import Notifier
from .settlement import tell_confirmed, walk_to_confirmed
from .states import InvalidTransition, OrderStatus

log = logging.getLogger(__name__)
S = OrderStatus
OPEN = ("pending", "unknown")
MAX_REQUESTS = 5
UNKNOWN_TO_STAFF = timedelta(minutes=30)
SIGNED = {"amount", "currency", "merchantOrderId", "status", "transactionId", "transactionResponseCode"}

ADDRESS = re.compile(r"(?<![\w.@-])[a-z0-9][a-z0-9._-]{1,48}@instapay(?![\w.@-])", re.I)
_AROUND = re.compile(r"(?:عنواني|عنوان|العنوان|حسابي|حساب|الحساب|ده|دا|هو|انستا|إنستا|باي|على|my|address|is|instapay|[\s:،,.\-])*", re.I)


class BadSignature(Exception):
    pass


@dataclass
class Result:
    outcome: str
    order_id: int | None = None
    request_id: int | None = None
    code: str = ""
    note: str = ""
    key: str = ""


def payer_address(text: str) -> str | None:
    """The customer's InstaPay address, only when the message is just that."""
    found = ADDRESS.findall(text)
    if len(found) != 1 or not _AROUND.fullmatch(ADDRESS.sub(" ", text)):
        return None
    return found[0].lower()


def open_request(db: Database, order_id: int) -> sqlite3.Row | None:
    return db.one("SELECT * FROM payment_requests WHERE order_id = ? AND status IN (?, ?) ORDER BY id DESC LIMIT 1", (order_id, *OPEN))


def status_line(db: Database, settings: Settings, order: sqlite3.Row) -> str:
    if not settings.kashier_on or order["status"] != S.AWAITING_PROOF:
        return M.STATUS_LINES[order["status"]]
    waiting = open_request(db, order["id"])
    return M.PAY_WAITING.format(address=waiting["payer_address"]) if waiting else M.PAY_NEEDS_ADDRESS


# --- asking ------------------------------------------------------------------

async def request_payment(db: Database, settings: Settings, order_id: int, address: str, *,
                          transport: httpx.AsyncBaseTransport | None = None) -> Result:
    """sent | unknown | failed | already_waiting | too_many | shop_address | order_not_open"""
    if address.lower() in {a.lower() for a in settings.shop.accounts}:
        return Result("shop_address", order_id)
    with db.transaction() as conn:  # stored before the call, as "unknown", so a crash can never cause a second request
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None or order["status"] != S.AWAITING_PROOF:
            return Result("order_not_open", order_id)
        earlier = conn.execute("SELECT status FROM payment_requests WHERE order_id = ?", (order_id,)).fetchall()
        if any(r["status"] != "failed" for r in earlier):
            return Result("already_waiting", order_id)
        if len(earlier) >= MAX_REQUESTS:
            return Result("too_many", order_id)
        reference = f"{order['order_number']}-{len(earlier) + 1}"
        request_id = conn.execute(
            "INSERT INTO payment_requests(order_id, reference, amount_piastres, payer_address, status, created_at, updated_at) "
            "VALUES (?,?,?,?,'unknown',?,?)", (order_id, reference, order["deposit_piastres"], address, now_iso(), now_iso())).lastrowid
    sent = await K.request_to_pay(settings, reference=reference, amount_piastres=order["deposit_piastres"],
                                  payer_address=address, transport=transport)
    with db.transaction() as conn:  # the payment itself may already have been reported meanwhile
        conn.execute("UPDATE payment_requests SET status = ?, response_code = ?, kashier_order_id = ?, updated_at = ? "
                     "WHERE id = ? AND status = 'unknown'", (sent.status, sent.code, sent.kashier_order_id, now_iso(), request_id))
        add_audit(conn, order_id, "system", "payment_requested", reference=reference, result=sent.status, code=sent.code)
    return Result("sent" if sent.status == "pending" else sent.status, order_id, request_id, sent.code)


def reply_to_customer(result: Result, order: sqlite3.Row, address: str) -> str:
    text = {"sent": M.PAY_SENT, "unknown": M.PAY_UNKNOWN, "already_waiting": M.PAY_ALREADY_WAITING,
            "shop_address": M.PAY_SHOP_ADDRESS}.get(result.outcome)
    if result.outcome == "failed":
        return M.PAY_FAILED.get(result.code, M.PAY_FAILED_OTHER)
    if text is None:
        return M.STATUS_LINES[order["status"]]
    return text.format(address=address, amount=format_egp(order["deposit_piastres"]), order_number=order["order_number"])


# --- what Kashier reports ------------------------------------------------------

def receive_event(db: Database, settings: Settings, raw: bytes, signature: str) -> Result:
    """Check and store one webhook. BadSignature when it is not provably from Kashier."""
    try:
        body = json.loads(raw)
        data, event = body["data"], body["event"]
        if not SIGNED <= set(data["signatureKeys"]):
            raise BadSignature
        expected = K.sign_event(data, settings.kashier_api_key)
        reference, amount = str(data["merchantOrderId"]), egp_to_piastres(data["amount"])
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BadSignature from exc
    if not hmac.compare_digest(expected.encode(), signature.lower().encode()):
        raise BadSignature
    return _record(db, reference=reference, event=event, status=data["status"], amount=amount, currency=data["currency"],
                   transaction_id=str(data["transactionId"]), code=str(data["transactionResponseCode"]))


def _record(db: Database, *, reference: str, event: str, status: str, amount: int | None, currency: str,
            transaction_id: str, code: str) -> Result:
    with db.transaction() as conn:
        request = conn.execute("SELECT * FROM payment_requests WHERE reference = ?", (reference,)).fetchone()
        if request is None:
            log.info("Kashier event for a payment that is not ours; ignored")
            return Result("ignored")
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (request["order_id"],)).fetchone()

        def done(outcome: str, note: str = "", new_status: str | None = None) -> Result:
            if new_status:
                conn.execute("UPDATE payment_requests SET status = ?, response_code = ?, transaction_id = ?, updated_at = ? WHERE id = ?",
                             (new_status, code, transaction_id, now_iso(), request["id"]))
            if note:
                conn.execute("UPDATE orders SET needs_staff_contact = 1 WHERE id = ?", (order["id"],))
            add_audit(conn, order["id"], "system", "kashier_event", operation=event, status=status, result=outcome, code=code,
                      amount=format_egp(amount) if amount is not None else None, currency=currency, transaction_id=transaction_id)
            return Result(outcome, order["id"], request["id"], code, note, f"{event}:{transaction_id}")

        if event in ("refund", "partial_refund", "void", "reversal") and status == "SUCCESS":
            return done("needs_staff", M.MONEY_BACK)
        if event != "pay" or status not in ("SUCCESS", "FAILURE"):
            return done("ignored")
        if status == "FAILURE":
            return done("failed", new_status="failed") if request["status"] in OPEN else done("ignored")

        stored = "KASHIER:" + transaction_id
        if conn.execute("SELECT 1 FROM received_transfers WHERE reference_norm = ?", (stored,)).fetchone():
            return Result("duplicate", order["id"], request["id"])
        paid_before = request["status"] == "paid"
        if currency != "EGP" or code not in ("00", "00000") or amount is None or amount < request["amount_piastres"]:
            return done("needs_staff", M.MONEY_ODD, None if paid_before else "review")
        conn.execute("INSERT INTO received_transfers(reference_norm, amount_piastres, received_at, order_id, created_at) VALUES (?,?,?,?,?)",
                     (stored, amount, now_iso(), order["id"], now_iso()))
        if order["status"] == S.CONFIRMED:
            return done("needs_staff", M.MONEY_TWICE, None if paid_before else "paid")
        try:
            walk_to_confirmed(conn, order)
        except InvalidTransition:
            return done("needs_staff", M.MONEY_FOR_CANCELLED, "paid")
        conn.execute("UPDATE payment_proofs SET review_status='ACCEPTED', reviewed_at=? WHERE order_id=? AND review_status='PENDING'",
                     (now_iso(), order["id"]))
        return done("confirmed", new_status="paid")


async def tell(db: Database, settings: Settings, notifier: Notifier, result: Result) -> None:
    """Messages that follow from a stored result. Safe to repeat."""
    if result.outcome == "confirmed":
        await tell_confirmed(db, notifier, result.order_id)
    elif result.outcome == "failed":
        order, binding = O.get_order(db, result.order_id), O.get_binding(db, result.order_id)
        if binding and order["status"] == S.AWAITING_PROOF:
            await notifier.notify(order["id"], binding["chat_id"], "payment_failed", M.PAY_FAILED.get(result.code, M.PAY_FAILED_OTHER),
                                  dedupe_key=f"pay_failed:{result.request_id}")
    elif result.outcome == "needs_staff":
        await _tell_staff(db, settings, notifier, result.order_id, result.note, f"money:{result.request_id}:{result.key}")


async def _tell_staff(db: Database, settings: Settings, notifier: Notifier, order_id: int, note: str, key: str) -> None:
    order = O.get_order(db, order_id)
    if settings.staff_chat_id:
        await notifier.notify(order_id, settings.staff_chat_id, "staff_alert", M.MONEY_ALERT.format(
            order_number=order["order_number"], note=note, link=f"{settings.base_url}/admin/orders/{order_id}"), dedupe_key=key)


# --- when an event gets lost -----------------------------------------------------

async def check_waiting(db: Database, settings: Settings, notifier: Notifier, now: datetime | None = None,
                        transport: httpx.AsyncBaseTransport | None = None) -> None:
    now = now or utcnow()
    for request in db.all("SELECT * FROM payment_requests WHERE status IN (?, ?) ORDER BY id", OPEN):
        age = now - parse_iso(request["created_at"])
        if age < timedelta(minutes=1):
            continue
        found = await K.find_order(settings, request["reference"], transport)
        for t in (found or {}).get("transactions") or []:
            # A failure counts only once Kashier has settled it; a success only when the money was captured.
            settled = (found.get("status") == "CAPTURED" if t.get("status") == "SUCCESS" else t.get("reconcilation") == "OK")
            if t.get("operation") == "pay" and t.get("transactionId") and settled:
                await tell(db, settings, notifier, _record(
                    db, reference=request["reference"], event="pay", status=t.get("status"), amount=egp_to_piastres(t.get("amount")),
                    currency=t.get("currency"), transaction_id=str(t["transactionId"]), code=str(t.get("transactionResponseCode") or "")))
        still = db.one("SELECT status FROM payment_requests WHERE id = ?", (request["id"],))["status"]
        limit = UNKNOWN_TO_STAFF if still == "unknown" else timedelta(hours=settings.expiry_hours)
        if still in OPEN and age > limit:
            await _tell_staff(db, settings, notifier, request["order_id"], M.MONEY_NO_ANSWER, f"money_wait:{request['id']}")


def staff_close_request(db: Database, request_id: int, staff: str) -> int:
    """Lets the customer try again. If the old request is paid after all, the payment still counts."""
    with db.transaction() as conn:
        request = conn.execute("SELECT * FROM payment_requests WHERE id = ?", (request_id,)).fetchone()
        if request is None or request["status"] not in OPEN:
            raise O.ActionRejected("طلب الدفع ده مش مفتوح.")
        conn.execute("UPDATE payment_requests SET status = 'failed', updated_at = ? WHERE id = ?", (now_iso(), request_id))
        add_audit(conn, request["order_id"], "staff", "payment_request_closed", staff=staff, reference=request["reference"])
        return request["order_id"]
