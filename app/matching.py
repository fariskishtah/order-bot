"""Which incoming transfer pays for which order.

The bank's message is the truth; a screenshot only helps to find the order. Strongest first:

1. The same reference in both, or typed by the customer. Then the bank's amount counts, whatever else the picture shows or hides.
2. The rest of a deposit, from the person who already paid a part of it.
3. The picture hides its reference (InstaPay's normal screen does). Then the exact amount and the time must fit,
   and nobody else may fit: one free transfer, and no other customer who could have sent it.
4. The exact amount from a payer with the customer's own three names, even without a picture.
5. With `unique_deposit`, an amount that only one order asked for, even without a picture.

2 to 5 are off unless `match_without_reference` is on. Money below the deposit is kept for the order and the rest is awaited.
Anything else is left for the customer to clear up or for staff. Nothing here changes an order.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import timedelta

from . import rules as R
from .analysis.base import Extraction
from .config import Settings
from .db import parse_iso
from .money import egp_to_piastres
from .names import is_customer, matches_customer, same_person, words
from .states import REOPEN_DAYS
from .states import OrderStatus as S

PHOTO_AFTER_TRANSFER = timedelta(minutes=30)  # how far a picture without a date may be from its transfer
DATE_DIFFERENCE = timedelta(minutes=3)        # a date on the picture and the bank's, for the same transfer
RIVAL_AGE = timedelta(hours=24)
# Not decided by a person, so new facts from the bank may still change the result.
UNDECIDED = ("PENDING", "AUTO_MISMATCH", "AUTO_INCOMPLETE")
_WAITING = (str(S.AWAITING_PROOF), str(S.PROCESSING_PROOF), str(S.NEEDS_REVIEW))


def _proofs(conn: sqlite3.Connection, order_id: int) -> list[sqlite3.Row]:
    """Newest first. A reused picture or reference is always for a person to judge."""
    return conn.execute(
        f"SELECT * FROM payment_proofs WHERE order_id = ? AND analysis_mode != 'simulation' AND overall_result IS NOT NULL "
        f"AND overall_result != ? AND review_status IN ({', '.join('?' * len(UNDECIDED))}) ORDER BY id DESC",
        (order_id, R.FLAGGED, *UNDECIDED)).fetchall()


def _photo_amount(conn: sqlite3.Connection, proof: sqlite3.Row) -> int | None:
    return egp_to_piastres(Extraction.model_validate_json(proof["extraction_json"]).amount_egp) if proof["extraction_json"] else None


def _free_transfers(conn: sqlite3.Connection, order: sqlite3.Row, tolerance_minutes: int) -> list[sqlite3.Row]:
    earliest = parse_iso(order["created_at"]) - timedelta(minutes=tolerance_minutes)
    return [t for t in conn.execute("SELECT * FROM received_transfers WHERE order_id IS NULL ORDER BY id").fetchall()
            if parse_iso(t["received_at"]) >= earliest]


def _has_instapay_number(transfer: sqlite3.Row) -> bool:
    """Some banks write a code of their own, or nothing. Then a number on the picture neither proves nor excludes the transfer."""
    return bool(re.fullmatch(r"\d{10,16}", transfer["reference_norm"]))


def still_due(conn: sqlite3.Connection, order: sqlite3.Row) -> int:
    """What is left of the deposit after the transfers already counted for this order."""
    paid = conn.execute("SELECT COALESCE(SUM(amount_piastres), 0) AS n FROM received_transfers WHERE order_id = ?", (order["id"],)).fetchone()["n"]
    return max(order["deposit_piastres"] - paid, 0)


def usual_deposit(settings: Settings, order: sqlite3.Row) -> int:
    """What the shop needs. With `unique_deposit` the order asks for a few pounds more, only to tell customers apart."""
    return min(settings.deposit_piastres, order["deposit_piastres"]) if settings.unique_deposit else order["deposit_piastres"]


def by_reference(conn: sqlite3.Connection, order: sqlite3.Row, settings: Settings) -> tuple[sqlite3.Row, sqlite3.Row] | None:
    free = {t["reference_norm"]: t for t in _free_transfers(conn, order, settings.clock_tolerance_minutes)}
    for proof in _proofs(conn, order["id"]):
        transfer = free.get(proof["txn_ref_normalized"])
        if transfer:  # possibly only a part of the deposit
            return transfer, proof
    return None


def by_number(conn: sqlite3.Connection, order: sqlite3.Row, reference: str, settings: Settings) -> sqlite3.Row | None:
    return next((t for t in _free_transfers(conn, order, settings.clock_tolerance_minutes) if t["reference_norm"] == reference), None)


def _same_moment(proof: sqlite3.Row, transfer: sqlite3.Row) -> bool:
    received = parse_iso(transfer["received_at"])
    shown, _ = R.parse_transfer_datetime(Extraction.model_validate_json(proof["extraction_json"]).transfer_datetime)
    if shown:
        return abs(shown - received) <= DATE_DIFFERENCE
    return abs(parse_iso(proof["created_at"]) - received) <= PHOTO_AFTER_TRANSFER


def _open_orders(conn: sqlite3.Connection, besides: int) -> list[sqlite3.Row]:
    """Other customers' orders that wait for money. The same customer's other orders do not compete."""
    return conn.execute(
        f"SELECT o.* FROM orders o JOIN telegram_bindings b ON b.order_id = o.id "
        f"WHERE o.id != ? AND o.status IN ({', '.join('?' * len(_WAITING))}) "
        "AND b.telegram_user_id NOT IN (SELECT telegram_user_id FROM telegram_bindings WHERE order_id = ?)",
        (besides, *_WAITING, besides)).fetchall()


def _could_be_someone_else(conn: sqlite3.Connection, order: sqlite3.Row, transfer: sqlite3.Row, settings: Settings) -> bool:
    """Another customer who was told where to pay before this money came, and has not shown that they sent something else."""
    received, own_due = parse_iso(transfer["received_at"]), still_due(conn, order)
    rivals = _open_orders(conn, order["id"])
    if matches_customer(transfer["sender_name"], order["customer_name"]):
        return any(matches_customer(transfer["sender_name"], r["customer_name"]) for r in rivals)
    for rival in rivals:
        created = parse_iso(rival["created_at"])
        if not received - RIVAL_AGE <= created <= received + timedelta(minutes=settings.clock_tolerance_minutes):
            continue
        proofs = _proofs(conn, rival["id"])
        if settings.unique_deposit and not proofs and transfer["amount_piastres"] == own_due != still_due(conn, rival):
            continue  # was asked for another amount; a part or the usual deposit could be from anyone
        if payers := [t["sender_name"] for t in _claimed(conn, rival["id"])]:  # paid a part, so we know what is missing and maybe who pays
            another = words(transfer["sender_name"]) and all(words(p) for p in payers)
            if any(same_person(transfer["sender_name"], p) for p in payers) or (transfer["amount_piastres"] == still_due(conn, rival) and not another):
                return True
        elif not proofs:
            return True
        if any((p["txn_ref_normalized"] is None or not _has_instapay_number(transfer))
               and _photo_amount(conn, p) in (None, transfer["amount_piastres"]) for p in proofs):
            return True
    return False


def _only_the_amount_is_short(conn: sqlite3.Connection, proof: sqlite3.Row) -> bool:
    """A successful transfer in the picture, with nothing wrong except that it may be a part of the deposit."""
    checks = {c["check_key"]: c["outcome"] for c in conn.execute("SELECT * FROM rule_checks WHERE proof_id = ?", (proof["id"],))}
    return (all(checks.get(k) == R.PASS for k in ("readable", "status")) and checks.get("amount") in (R.PASS, R.FAIL)
            and not any(v == R.FAIL for k, v in checks.items() if k != "amount"))


def by_amount_and_time(conn: sqlite3.Connection, order: sqlite3.Row, settings: Settings) -> tuple[sqlite3.Row, sqlite3.Row] | None:
    if not settings.match_without_reference:
        return None
    for proof in reversed(_proofs(conn, order["id"])):
        if proof["analysis_status"] != "ok" or not _only_the_amount_is_short(conn, proof):
            continue
        amount = _photo_amount(conn, proof)
        rounded = amount == usual_deposit(settings, order) != order["deposit_piastres"]  # what strangers send too
        fits = [t for t in _free_transfers(conn, order, settings.clock_tolerance_minutes)
                if t["amount_piastres"] == amount and _same_moment(proof, t) and not (proof["txn_ref_normalized"] and _has_instapay_number(t))
                and (not rounded or matches_customer(t["sender_name"], order["customer_name"]))]
        if not fits or any(not same_person(t["sender_name"], fits[0]["sender_name"]) for t in fits[1:]):
            continue  # two halves from one person are the same to us; from two people they are not
        if not _could_be_someone_else(conn, order, fits[0], settings):
            return fits[0], proof
    return None


def _claimed(conn: sqlite3.Connection, order_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM received_transfers WHERE order_id = ? AND reference_norm NOT LIKE 'CARD:%' ORDER BY id",
                        (order_id,)).fetchall()


def _gap(a: sqlite3.Row, b: sqlite3.Row) -> timedelta:
    return abs(parse_iso(a["received_at"]) - parse_iso(b["received_at"]))


def by_same_payer(conn: sqlite3.Connection, order: sqlite3.Row, settings: Settings) -> tuple[sqlite3.Row, None] | None:
    """4 pounds and then 1: the second transfer needs no picture."""
    claimed = _claimed(conn, order["id"])
    if not settings.match_without_reference or not claimed:
        return None
    due, close = still_due(conn, order), timedelta(minutes=settings.part_payment_minutes)
    for t in _free_transfers(conn, order, settings.clock_tolerance_minutes):
        gap, exact = min(_gap(t, c) for c in claimed), t["amount_piastres"] == due
        if any(same_person(t["sender_name"], c["sender_name"]) for c in claimed):
            if (gap <= close or (exact and gap <= RIVAL_AGE)) and not _pays_another_order_too(conn, order, t):
                return t, None
        elif not words(t["sender_name"]) or not any(words(c["sender_name"]) for c in claimed):  # the bank does not say who
            if exact and gap <= close and not _could_be_someone_else(conn, order, t, settings):
                return t, None
    return None


def _pays_another_order_too(conn: sqlite3.Connection, order: sqlite3.Row, transfer: sqlite3.Row) -> bool:
    others = conn.execute("SELECT DISTINCT t.sender_name FROM received_transfers t JOIN orders o ON o.id = t.order_id "
                          "WHERE o.id != ? AND o.status IN (?, ?)", (order["id"], str(S.AWAITING_PROOF), str(S.NEEDS_REVIEW))).fetchall()
    return any(same_person(transfer["sender_name"], o["sender_name"]) for o in others)


def by_payer_name(conn: sqlite3.Connection, order: sqlite3.Row, settings: Settings) -> tuple[sqlite3.Row, None] | None:
    if not settings.match_without_reference:
        return None
    other_number = any(p["txn_ref_normalized"] for p in _proofs(conn, order["id"]))  # then the picture speaks about other money
    due, latest = still_due(conn, order), parse_iso(order["created_at"]) + RIVAL_AGE
    fits = [t for t in _free_transfers(conn, order, settings.clock_tolerance_minutes)
            if t["amount_piastres"] == due and parse_iso(t["received_at"]) <= latest and not (other_number and _has_instapay_number(t))
            and is_customer(t["sender_name"], order["customer_name"])]
    if len(fits) != 1 or any(matches_customer(fits[0]["sender_name"], o["customer_name"]) for o in _open_orders(conn, order["id"])):
        return None
    return fits[0], None


def by_own_amount(conn: sqlite3.Connection, order: sqlite3.Row, settings: Settings) -> tuple[sqlite3.Row, None] | None:
    asked = order["deposit_piastres"]
    if not (settings.match_without_reference and settings.unique_deposit) or asked == usual_deposit(settings, order):
        return None  # the usual deposit is also what people pay outside the bot
    if still_due(conn, order) != asked or _proofs(conn, order["id"]):
        return None  # a picture has its own rules
    created = parse_iso(order["created_at"])
    if conn.execute("SELECT 1 FROM orders WHERE id != ? AND deposit_piastres = ? AND status != ? AND created_at >= ?",
                    (order["id"], asked, str(S.CONFIRMED), (created - timedelta(days=REOPEN_DAYS)).isoformat(timespec="seconds"))).fetchone():
        return None  # an earlier customer who was asked for the same may be paying late
    fits = [t for t in _free_transfers(conn, order, settings.clock_tolerance_minutes)
            if t["amount_piastres"] == asked and parse_iso(t["received_at"]) <= created + RIVAL_AGE]
    return (fits[0], None) if len(fits) == 1 else None


def picture_of(conn: sqlite3.Connection, order_id: int, transfer: sqlite3.Row) -> sqlite3.Row | None:
    """The waiting picture that a person must have meant when giving this transfer to the order."""
    return next((p for p in _proofs(conn, order_id)
                 if (p["txn_ref_normalized"] in (None, transfer["reference_norm"]) or not _has_instapay_number(transfer))
                 and _photo_amount(conn, p) in (None, transfer["amount_piastres"])), None)


def already_counted(conn: sqlite3.Connection, order_id: int, proof: sqlite3.Row) -> bool:
    """The picture shows a part that was added before the picture came."""
    claimed = _claimed(conn, order_id)
    if proof["txn_ref_normalized"] and all(_has_instapay_number(t) for t in claimed):
        return any(t["reference_norm"] == proof["txn_ref_normalized"] for t in claimed)
    amount = _photo_amount(conn, proof)
    if amount is None or not _only_the_amount_is_short(conn, proof):
        return False
    pictures = [p for p in conn.execute("SELECT * FROM payment_proofs WHERE order_id = ? AND review_status = 'PART_PAYMENT'", (order_id,))
                if _photo_amount(conn, p) == amount]
    return sum(t["amount_piastres"] == amount and _same_moment(proof, t) for t in claimed) > len(pictures)


def claim_for_staff(conn: sqlite3.Connection, order_id: int, tolerance_minutes: int = 10) -> int | None:
    """Staff confirmed by hand: take the money out of the free transfers, so it cannot pay for another order too."""
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    free = _free_transfers(conn, order, tolerance_minutes)
    chosen = None
    for proof in conn.execute("SELECT * FROM payment_proofs WHERE order_id = ? ORDER BY id DESC", (order_id,)).fetchall():
        chosen = next((t for t in free if t["reference_norm"] == proof["txn_ref_normalized"]), None)
        if chosen is None and proof["extraction_json"]:
            amount = _photo_amount(conn, proof)
            near = [t for t in free if t["amount_piastres"] == amount and _same_moment(proof, t)]
            near = near or [t for t in free if _same_moment(proof, t)]  # staff saw the money, so a misread amount is no obstacle
            chosen = near[0] if len(near) == 1 else None
        if chosen is not None:
            conn.execute("UPDATE received_transfers SET order_id = ? WHERE id = ? AND order_id IS NULL", (order_id, chosen["id"]))
            return chosen["id"]
    return None


def likely_orders(conn: sqlite3.Connection, transfer: sqlite3.Row, settings: Settings) -> list[sqlite3.Row]:
    """Orders that money without an owner may belong to, the likeliest last. Empty for the owner's private transfers."""
    received = parse_iso(transfer["received_at"])
    rows = conn.execute("SELECT o.*, EXISTS (SELECT 1 FROM payment_proofs p WHERE p.order_id = o.id) AS has_proof "
                        "FROM orders o JOIN telegram_bindings b ON b.order_id = o.id ORDER BY o.id").fetchall()
    found = []
    for o in rows:
        if not received - 2 * RIVAL_AGE <= parse_iso(o["created_at"]) <= received + timedelta(minutes=settings.clock_tolerance_minutes):
            continue
        same_payer = any(same_person(transfer["sender_name"], c["sender_name"]) for c in _claimed(conn, o["id"]))
        waits = o["status"] != S.CONFIRMED and transfer["amount_piastres"] <= o["total_piastres"] and (
            o["has_proof"] or transfer["amount_piastres"] in (o["deposit_piastres"], usual_deposit(settings, o))
            or matches_customer(transfer["sender_name"], o["customer_name"]))
        if same_payer or waits:
            named = matches_customer(transfer["sender_name"], o["customer_name"])
            found.append(((same_payer, named, transfer["amount_piastres"] == o["deposit_piastres"], o["has_proof"], o["id"]), o))
    return [o for _, o in sorted(found, key=lambda f: f[0])]
