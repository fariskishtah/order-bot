"""Confirms orders from money that actually arrived, never from how a screenshot looks.

InstaPay: the bank's incoming-transfer message gives a reference and an amount. An order is confirmed
only when an unused incoming transfer belongs to it, as decided in matching.py.
Card: the payment gateway reports the paid order directly, so no screenshot is involved.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from datetime import datetime, timedelta

from . import messages_ar as M
from . import orders as O
from .analysis.local_ocr import MONTHS, clean, parse_date, parse_number
from .config import CAIRO, Settings
from .db import Database, add_audit, now_iso, parse_iso, utcnow
from .matching import RIVAL_AGE, by_amount_and_time, by_number, by_own_amount, by_payer_name, by_reference, by_same_payer, picture_of, still_due, usual_deposit
from .money import egp_to_piastres, format_egp
from .notifier import Notifier
from .rules import normalize_reference
from .states import InvalidTransition, OrderStatus, reopen_expired, transition

S = OrderStatus
NO_NUMBER = "SMS:"  # begins our own mark for a transfer whose message has no number
SAME_MESSAGE = timedelta(minutes=1)
_LABEL = r"(?:رقم\s+مرجعي|الرقم\s+المرجعي|رقم\s+المرجع|رقم\s+العملي[ةه]|رقم\s+المعامل[ةه]|\bref(?:erence)?)"
_NUMBER = re.compile(_LABEL + r"\D{0,8}(?<![A-Za-z])(\d{10,16})(?![0-9A-Za-z])", re.I)
_CODE = re.compile(_LABEL + r"[^0-9A-Za-z]{0,8}(?:(?:number|num|no|id)\b[^0-9A-Za-z]{0,8})?((?=[A-Za-z-]*\d)[0-9A-Za-z-]{6,40})", re.I)


class SmsNotUnderstood(Exception):
    pass


class SmsUnreadable(SmsNotUnderstood):
    """Money came in, but the message is worded in a way we cannot read. Staff must hear about it."""


def parse_bank_sms(text: str, arrived: datetime | None = None) -> dict:
    """`arrived` is when the phone got the message. A message without a number counts only when that is known,
    because nothing else tells a repeated message from a second payment."""
    text, now = re.sub(r"[\u064b-\u0652\u0640]", "", clean(text)), (arrived or utcnow()).astimezone(CAIRO)
    if not _is_money_in(text):
        raise SmsNotUnderstood("not an incoming transfer")
    if re.search(r"\b(?:رد|برد|استرداد|عكس|عكسي|مرتجع|ل[من] [يت]تم|تعذر|فشل|revers\w*|refund\w*|return\w*|failed|not)\b",
                 re.split(r"\b(?:من|from)\b", text, maxsplit=1)[0] if "تحويل لحظي" in text else text, re.I):
        raise SmsNotUnderstood("returned or failed, not a new payment")
    amount, number = _amount(text), _NUMBER.search(text) or _CODE.search(text)
    if amount is None or not (number or (arrived and _is_clearly_an_instant_transfer(text))):
        raise SmsUnreadable("amount or reference is missing")
    # Some banks write no date. The message comes within seconds, and its reference can only be used once.
    when = (number and _sms_time(text[number.end():], now)) or _sms_time(text, now) or now
    reference = number.group(1) if number else f"{NO_NUMBER}{hashlib.sha256(text.encode()).hexdigest()[:16]}:{int(now.timestamp())}"
    return {"amount_piastres": amount, "reference": reference, "received_at": when.isoformat(),
            "sender_name": _payer(text[:number.start()] if number else text)}


def _is_money_in(text: str) -> bool:
    if re.search(r"استلام\s+(?:ال)?طلب|\brequest", text, re.I):
        return False  # the owner asked the bank to send money, or a shop to give it back
    return bool(re.search(r"استلام|استقبلت|[اإ]ضاف[ةه]|received|credited", text, re.I)
                or (re.search(r"(?:الى|إلى)\s+حسابك", text) and not re.search(r"خصم|من\s+حساب", text)))


def _is_clearly_an_instant_transfer(text: str) -> bool:
    return bool(re.search(r"لحظي|\bIPN\b|insta\s?pay|[اإ]نستا\s?باي", text, re.I)
                and not re.search(r"خصم|سحب|شراء|من\s+حساب|debited|charged|\bsent\b|\bpaid\b", text, re.I))


def _amount(text: str) -> int | None:
    text = re.split(r"رصيد|المتاح|balance|available", text, flags=re.I)[0]  # what is left in the account is not what came
    found = (re.search(r"(?:بمبلغ|مبلغ|egp|amount)\s*:?\s*(\d[\d.,]*)", text, re.I)
             or re.search(r"(\d[\d.,]*)\s*(?:egp|جم|ج\.?\s?م|جنيه)", text, re.I))
    return egp_to_piastres(parse_number(found.group(1))) if found else None


def _sms_time(text: str, now: datetime) -> datetime | None:
    """Also reads 22-DEC-2026, 22-12 or 12-22, and 22/12/26 or 26-12-22: of the days it could mean, the nearest to now."""
    text = re.sub(r"(\d{1,2})[-/ ]([A-Za-z]{3})[-/ ](20\d{2})",
                  lambda m: f"{m[3]}-{MONTHS[m[2].lower()]}-{m[1]}" if m[2].lower() in MONTHS else m[0], text)
    if when := parse_date(text):
        return when
    short = re.search(r"(?<![\d/.-])(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2}))?(?![\d/-])", text)
    if not short:
        return None
    a, b, c = short.groups()
    days = [(f"20{c}", b, a), (f"20{a:0>2}", b, c)] if c else [(now.year + n, *m) for n in (-1, 0, 1) for m in ((b, a), (a, b))]
    times = [parse_date(f"{text[:short.start()]}{year}-{month}-{day}{text[short.end():]}") for year, month, day in days]
    return min((t for t in times if t), key=lambda t: abs(t - now), default=None)


def _payer(before_reference: str) -> str:
    """The name after "from", up to the date or the reference number, or "" when the bank does not write one."""
    if wallet := re.search(r"المسجل\s+ب[اإ]سم\s+([^\d:]{3,80}?)\s+على", before_reference):
        return wallet.group(1).strip()
    found = re.search(r"(?:^|\s)(?:من|from)\s+([^\d:@]{3,80}?)(?=\s+(?:يوم|بتاريخ|الساع[ةه]|ف[يى]|رقم|برقم|ب|عبر|عن|on|at|via)(?:\s|$)|$)",
                      before_reference.split("بمبلغ")[-1].strip(" .,،-:"), re.I)
    return re.split(r"\s(?:من|from)\s", found.group(1), flags=re.I)[-1].strip(" .,،-") if found else ""


def record_transfer(db: Database, *, reference: str, amount_piastres: int, received_at: str, sender_name: str = "") -> bool:
    """False when this transfer is already stored (banks and phones resend messages)."""
    with db.transaction() as conn:
        if reference.startswith(NO_NUMBER):
            same_text = normalize_reference(reference).rpartition(":")[0] + ":"
            for t in conn.execute("SELECT received_at FROM received_transfers WHERE substr(reference_norm, 1, ?) = ?", (len(same_text), same_text)):
                if abs(parse_iso(t["received_at"]) - parse_iso(received_at)) < SAME_MESSAGE:
                    return False
        cur = conn.execute("INSERT OR IGNORE INTO received_transfers(reference_norm, amount_piastres, received_at, created_at, sender_name) "
                           "VALUES (?, ?, ?, ?, ?)", (normalize_reference(reference), amount_piastres, received_at, now_iso(), sender_name))
        return cur.rowcount == 1


def walk_to_confirmed(conn: sqlite3.Connection, order: sqlite3.Row) -> None:
    """Same path as every other order; the gateway's report stands in for the review. InvalidTransition when closed."""
    path = [S.AWAITING_CUSTOMER_START, S.AWAITING_PROOF, S.PROCESSING_PROOF, S.NEEDS_REVIEW, S.CONFIRMED]
    current = S(order["status"])
    for target in path[path.index(current) + 1:] if current in path else [S.CONFIRMED]:
        transition(conn, order["id"], target, extra_sets={"confirmed_at": now_iso()} if target == S.CONFIRMED else None)


def pay_button(settings: Settings):
    if not settings.shop.pay_link:
        return None
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    return InlineKeyboardMarkup([[InlineKeyboardButton(M.BUTTON_PAY, url=settings.shop.pay_link)]])


async def tell_unreadable(settings: Settings, notifier: Notifier) -> None:
    if settings.staff_chat_id:  # once a day is enough to make somebody look
        await notifier.notify(None, settings.staff_chat_id, "staff_alert", M.BANK_UNREADABLE,
                              dedupe_key=f"bank_unreadable:{utcnow().astimezone(CAIRO).date()}")


async def tell_confirmed(db: Database, notifier: Notifier, order_id: int) -> None:
    order, binding = O.get_order(db, order_id), O.get_binding(db, order_id)
    if binding:
        await notifier.notify(order_id, binding["chat_id"], "order_confirmed", M.CONFIRMED.format(
            order_number=order["order_number"], remaining=format_egp(O.left_to_collect(db, order))),
            dedupe_key=f"confirmed:{order_id}")


FINDERS = ((by_reference, "reference"), (by_same_payer, "same_payer"), (by_amount_and_time, "amount_and_time"), (by_payer_name, "payer_name"),
           (by_own_amount, "own_amount"))


def _count_money(conn: sqlite3.Connection, settings: Settings, order: sqlite3.Row, transfer: sqlite3.Row, proof: sqlite3.Row | None, actor: str, how: str) -> int | None:
    """Gives the transfer to the order and confirms it when the deposit is covered. Returns what is still due; None if the money was taken."""
    if conn.execute("UPDATE received_transfers SET order_id = ? WHERE id = ? AND order_id IS NULL", (order["id"], transfer["id"])).rowcount != 1:
        return None
    due = still_due(conn, order)
    if 0 < due <= order["deposit_piastres"] - usual_deposit(settings, order):
        # Only the few extra pounds are missing. The order is right with what came, and the courier collects the rest.
        conn.execute("UPDATE orders SET deposit_piastres = deposit_piastres - ? WHERE id = ?", (due, order["id"]))
        due = 0
    if proof:
        conn.execute("UPDATE payment_proofs SET review_status=?, reviewed_at=? WHERE id=?", ("PART_PAYMENT" if due else "ACCEPTED", now_iso(), proof["id"]))
    details = {"by": "bank_message", "matched_by": how, "transfer_id": transfer["id"], "proof_id": proof["id"] if proof else None}
    if not due:
        walk_to_confirmed(conn, order)
        add_audit(conn, order["id"], actor, "payment_confirmed", **details)
        return 0
    if order["status"] == S.NEEDS_REVIEW:
        transition(conn, order["id"], S.AWAITING_PROOF)
    elif order["status"] == S.AWAITING_CUSTOMER_START:
        transition(conn, order["id"], S.AWAITING_PROOF)
    conn.execute("UPDATE orders SET failed_attempts = 0, needs_staff_contact = 0 WHERE id = ?", (order["id"],))
    add_audit(conn, order["id"], actor, "part_payment", still_due=due, **details)
    return due


def _settle_once(conn: sqlite3.Connection, settings: Settings) -> dict[int, tuple[sqlite3.Row, int]]:
    """What the strongest finder that finds anything can place now."""
    for find, how in FINDERS:
        placed = {}
        for order in conn.execute("SELECT * FROM orders WHERE status IN (?, ?) ORDER BY id", (str(S.AWAITING_PROOF), str(S.NEEDS_REVIEW))).fetchall():
            found = find(conn, order, settings)
            due = _count_money(conn, settings, order, *found, "system", how) if found else None
            if due is not None:
                placed[order["id"]] = (order, due)
        if placed:
            return placed
    return {}


async def settle(db: Database, settings: Settings, notifier: Notifier) -> list[str]:
    """Confirm every order whose money has arrived. Safe to call at any time."""
    if not settings.auto_confirm:
        return []
    done: dict[int, tuple[sqlite3.Row, int]] = {}
    with db.transaction() as conn:
        while placed := _settle_once(conn, settings):  # each round uses up at least one transfer
            done |= placed
        conn.execute("UPDATE received_transfers SET sender_name = '' WHERE order_id IS NULL AND sender_name != '' AND created_at < ?",
                     ((utcnow() - 2 * RIVAL_AGE).isoformat(timespec="seconds"),))
        untold = conn.execute(  # the program stopped between saving the confirmation and sending it
            "SELECT o.id FROM orders o JOIN audit_events e ON e.order_id = o.id AND e.event_type = 'payment_confirmed' "
            "WHERE o.status = ? AND e.created_at >= ? AND NOT EXISTS (SELECT 1 FROM notifications n WHERE n.dedupe_key = 'confirmed:' || o.id)",
            (str(S.CONFIRMED), (utcnow() - RIVAL_AGE).isoformat(timespec="seconds"))).fetchall()
    for order, due in done.values():
        if due:
            await tell_part_payment(db, settings, notifier, order["id"])
    for order in untold:
        await tell_confirmed(db, notifier, order["id"])
    return [order["order_number"] for order, due in done.values() if not due]


def count_typed_number(conn: sqlite3.Connection, settings: Settings, order: sqlite3.Row, reference: str) -> int | None:
    """The customer typed the number that the bank wrote about free money. What is still due, or None when there is no such money."""
    transfer = by_number(conn, order, reference, settings) if settings.auto_confirm else None
    return _count_money(conn, settings, order, transfer, None, "customer", "typed_number") if transfer else None


async def tell_part_payment(db: Database, settings: Settings, notifier: Notifier, order_id: int, *, again: str = "") -> None:
    order, binding, paid = O.get_order(db, order_id), O.get_binding(db, order_id), O.money_received(db, order_id)
    if binding:
        await notifier.notify(order_id, binding["chat_id"], "part_payment", M.PART_PAYMENT.format(
            received=format_egp(paid), due=format_egp(max(order["deposit_piastres"] - paid, 0))),
            dedupe_key=f"part_payment:{order_id}:{paid}{again}", reply_markup=pay_button(settings))


async def staff_accept_transfer(db: Database, settings: Settings, notifier: Notifier, order_id: int, transfer_id: int, *, staff: str) -> str:
    """Staff say which order real money belongs to: confirmed | part | extra | taken | closed | busy"""
    with db.transaction() as conn:
        transfer = conn.execute("SELECT * FROM received_transfers WHERE id = ?", (transfer_id,)).fetchone()
        if transfer is None or transfer["order_id"] is not None:
            return "taken"
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order["status"] == S.CANCELLED:
            if not reopen_expired(conn, order_id):
                return "closed"
            order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order["status"] == S.PROCESSING_PROOF:
            return "busy"  # its picture is being read and may use this money in a moment
        if order["status"] == S.CONFIRMED:
            conn.execute("UPDATE received_transfers SET order_id = ? WHERE id = ?", (order_id, transfer_id))
            add_audit(conn, order_id, "staff", "extra_money", staff=staff, transfer_id=transfer_id)
            return "extra"
        due = _count_money(conn, settings, order, transfer, picture_of(conn, order_id, transfer), "staff", f"staff:{staff}")
    if due:
        await tell_part_payment(db, settings, notifier, order_id)
        return "part"
    await tell_confirmed(db, notifier, order_id)
    return "confirmed"


async def card_paid(db: Database, notifier: Notifier, *, order_number: str, gateway_reference: str,
                    amount_piastres: int) -> str:
    """confirmed | already_recorded | unknown_order | amount_too_low | order_not_open"""
    with db.transaction() as conn:
        order = conn.execute("SELECT * FROM orders WHERE order_number = ?", (order_number,)).fetchone()
        if order is None:
            return "unknown_order"
        if amount_piastres < order["deposit_piastres"]:
            return "amount_too_low"
        reference = "CARD:" + (normalize_reference(gateway_reference) or "")
        if conn.execute("SELECT 1 FROM received_transfers WHERE reference_norm = ?", (reference,)).fetchone():
            return "already_recorded"
        if order["status"] == S.CONFIRMED:
            return "order_not_open"
        try:
            walk_to_confirmed(conn, order)
        except InvalidTransition:
            return "order_not_open"
        conn.execute("INSERT INTO received_transfers(reference_norm, amount_piastres, received_at, order_id, created_at) "
                     "VALUES (?, ?, ?, ?, ?)", (reference, amount_piastres, now_iso(), order["id"], now_iso()))
        add_audit(conn, order["id"], "system", "payment_confirmed", by="card_gateway", reference=gateway_reference)
    await tell_confirmed(db, notifier, order["id"])
    return "confirmed"
