"""Order state machine. Every status change goes through `transition()`."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from enum import StrEnum

from .db import add_audit, now_iso


class OrderStatus(StrEnum):
    AWAITING_CUSTOMER_START = "AWAITING_CUSTOMER_START"
    AWAITING_PROOF = "AWAITING_PROOF"
    PROCESSING_PROOF = "PROCESSING_PROOF"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"


S = OrderStatus

ALLOWED_TRANSITIONS: dict[OrderStatus, set[OrderStatus]] = {
    S.AWAITING_CUSTOMER_START: {S.AWAITING_PROOF, S.CANCELLED},
    S.AWAITING_PROOF: {S.PROCESSING_PROOF, S.CANCELLED},
    # PROCESSING_PROOF -> AWAITING_PROOF: clear mismatch, or staff asks for a replacement.
    S.PROCESSING_PROOF: {S.NEEDS_REVIEW, S.AWAITING_PROOF, S.CANCELLED},
    # NEEDS_REVIEW -> CONFIRMED is only reachable through the staff confirm action.
    S.NEEDS_REVIEW: {S.CONFIRMED, S.AWAITING_PROOF, S.CANCELLED},
    # A confirmed order can only be cancelled by staff; uploads never reopen it.
    S.CONFIRMED: {S.CANCELLED},
    S.CANCELLED: set(),
}

STATUS_LABELS_AR = {
    S.AWAITING_CUSTOMER_START: "في انتظار فتح الشات",
    S.AWAITING_PROOF: "في انتظار صورة التحويل",
    S.PROCESSING_PROOF: "جاري تحليل الصورة",
    S.NEEDS_REVIEW: "في انتظار مراجعة الموظف",
    S.CONFIRMED: "مؤكد",
    S.CANCELLED: "ملغي",
}

OPEN_STATUSES = {S.AWAITING_CUSTOMER_START, S.AWAITING_PROOF, S.PROCESSING_PROOF, S.NEEDS_REVIEW}


class InvalidTransition(Exception):
    def __init__(self, order_id: int, current: str | None, target: str):
        super().__init__(f"order {order_id}: cannot move from {current} to {target}")
        self.order_id = order_id
        self.current = current
        self.target = target


REOPEN_DAYS = 7


def reopen_expired(conn: sqlite3.Connection, order_id: int) -> bool:
    """An order cancelled only because time ran out opens again when the customer pays late. One cancelled by a person does not."""
    last = conn.execute("SELECT event_type FROM audit_events WHERE order_id = ? AND event_type IN "
                        "('order_expired', 'order_cancelled', 'order_reopened') ORDER BY id DESC LIMIT 1", (order_id,)).fetchone()
    if last is None or last["event_type"] != "order_expired":
        return False
    now = now_iso()
    oldest = (datetime.fromisoformat(now) - timedelta(days=REOPEN_DAYS)).isoformat(timespec="seconds")
    cur = conn.execute("UPDATE orders SET status = ?, cancelled_at = NULL, updated_at = ? WHERE id = ? AND status = ? AND created_at >= ?",
                       (str(S.AWAITING_PROOF), now, order_id, str(S.CANCELLED), oldest))
    if cur.rowcount == 1:
        add_audit(conn, order_id, "system", "order_reopened")
    return cur.rowcount == 1


def can_transition(current: str, target: str) -> bool:
    return OrderStatus(target) in ALLOWED_TRANSITIONS.get(OrderStatus(current), set())


def transition(
    conn: sqlite3.Connection,
    order_id: int,
    target: OrderStatus,
    *,
    expected_from: set[OrderStatus] | None = None,
    extra_sets: dict[str, object] | None = None,
) -> str:
    """Atomically move an order to `target`.

    The UPDATE is conditional on the status we read, so a double click or a
    concurrent update cannot apply the same transition twice. Returns the old status.
    """
    row = conn.execute("SELECT status FROM orders WHERE id = ?", (order_id,)).fetchone()
    if row is None:
        raise InvalidTransition(order_id, None, target)
    current = row["status"]
    if expected_from is not None and OrderStatus(current) not in expected_from:
        raise InvalidTransition(order_id, current, target)
    if not can_transition(current, target):
        raise InvalidTransition(order_id, current, target)

    sets = {"status": str(target), "updated_at": now_iso()}
    if extra_sets:
        sets.update(extra_sets)
    assignments = ", ".join(f"{col} = :{col}" for col in sets)
    params = dict(sets, _id=order_id, _current=current)
    cur = conn.execute(f"UPDATE orders SET {assignments} WHERE id = :_id AND status = :_current", params)
    if cur.rowcount != 1:
        raise InvalidTransition(order_id, current, target)
    return current
