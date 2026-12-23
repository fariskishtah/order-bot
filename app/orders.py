"""Order creation, Telegram binding, and staff decisions."""

from __future__ import annotations

import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import timedelta
from html import escape

from . import messages_ar as M
from .config import CAIRO, Settings
from .db import Database, add_audit, now_iso, utcnow
from .matching import claim_for_staff
from .money import format_egp, left_after
from .notifier import Notifier
from .phone import normalize_phone
from .shop import Shop
from .states import OPEN_STATUSES, STATUS_LABELS_AR, InvalidTransition, OrderStatus, transition

S = OrderStatus
_ORDER_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I
_PHONE_RE = re.compile(r"^01[0125]\d{8}$")


class ValidationFailed(Exception):
    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(errors.values()))
        self.errors = errors


class DuplicateOrder(Exception):
    """The website already sent this external_id; carries the order created the first time."""

    def __init__(self, order: sqlite3.Row):
        super().__init__(order["order_number"])
        self.order = order


class ActionRejected(Exception):
    """A staff action that is not valid right now (wrong state, missing checkbox, ...)."""


def new_start_token() -> str:
    # 24 random bytes -> 32 URL-safe chars [A-Za-z0-9_-]; Telegram allows up to 64.
    return secrets.token_urlsafe(24)


def new_order_number(conn: sqlite3.Connection, prefix: str) -> str:
    day = utcnow().astimezone(CAIRO).strftime("%m%d")
    for _ in range(20):
        code = "".join(secrets.choice(_ORDER_ALPHABET) for _ in range(4))
        number = f"{prefix}-{day}-{code}"
        if conn.execute("SELECT 1 FROM orders WHERE order_number = ?", (number,)).fetchone() is None:
            return number
    raise RuntimeError("could not allocate an order number")


def pick_products(shop: Shop, quantities: dict[str, int]) -> list:
    """[(product, quantity)]. Unknown products and zero quantities are left out."""
    lines = []
    for sku, qty in quantities.items():
        product = shop.by_sku.get(sku)
        if product is None or qty <= 0:
            continue
        if qty > shop.max_qty:
            raise ValidationFailed({"products": f"أقصى كمية لكل منتج {shop.max_qty}."})
        if not product.in_stock:
            raise ValidationFailed({"products": f"«{product.name_ar}» مش متوفر دلوقتي."})
        lines.append((product, qty))
    if not lines:
        raise ValidationFailed({"products": "اختار منتج واحد على الأقل."})
    return lines


def validate_checkout(shop: Shop, name: str, phone: str, address: str, quantities: dict[str, int]) -> tuple[dict, list]:
    errors: dict[str, str] = {}
    name = " ".join(name.split())
    address = " ".join(address.split())
    phone = normalize_phone(phone)
    if not 2 <= len(name) <= 80:
        errors["name"] = "اكتب الاسم (من ٢ لـ ٨٠ حرف)."
    if not _PHONE_RE.match(phone):
        errors["phone"] = "اكتب رقم موبايل مصري صحيح (مثال: 01012345678)."
    if not 8 <= len(address) <= 300:
        errors["address"] = "اكتب عنوان التوصيل بالتفصيل."
    lines = []
    try:
        lines = pick_products(shop, quantities)
    except ValidationFailed as exc:
        errors |= exc.errors
    if errors:
        raise ValidationFailed(errors)
    return {"name": name, "phone": phone, "address": address}, lines


MOST_EXTRA = 10  # pounds


def _own_deposit(conn: sqlite3.Connection, deposit: int, total: int, piastres: bool) -> int:
    """The deposit plus something up to 10 pounds, different from every open order's. It is a part of the total, so nobody pays more.
    Never the plain deposit, which people also pay outside the bot. Piastres make 81 amounts out of every pound: .11 to .99 without
    .20, .30..., because .4 and .40 are the same and .04 is mistyped. Whole pounds are for payers whose app sends no piastres (wallets)."""
    since = (utcnow() - timedelta(days=2)).isoformat(timespec="seconds")
    taken = {o["deposit_piastres"] for o in conn.execute("SELECT deposit_piastres FROM orders WHERE status NOT IN (?, ?) AND created_at >= ?",
                                                         (str(S.CONFIRMED), str(S.CANCELLED), since))}
    extras = (e for e in range(MOST_EXTRA * 100) if e % 10 and e % 100 > 10) if piastres else range(100, MOST_EXTRA * 100 + 1, 100)
    return next((deposit + e for e in extras if deposit + e <= total and deposit + e not in taken), deposit)


def create_order(db: Database, settings: Settings, name: str, phone: str, address: str,
                 quantities: dict[str, int], *, external_id: str | None = None) -> sqlite3.Row:
    customer, lines = validate_checkout(settings.shop, name, phone, address, quantities)
    total = sum(p.price_piastres * q for p, q in lines)
    deposit = min(settings.deposit_piastres, total)
    now = now_iso()
    with db.transaction() as conn:
        if external_id:
            existing = conn.execute("SELECT o.* FROM external_orders e JOIN orders o ON o.id = e.order_id "
                                    "WHERE e.external_id = ?", (external_id,)).fetchone()
            if existing:
                raise DuplicateOrder(existing)
        if settings.unique_deposit:
            deposit = _own_deposit(conn, deposit, total, settings.unique_deposit == "piastres")
        number = new_order_number(conn, settings.shop.order_prefix)
        cur = conn.execute(
            "INSERT INTO orders(order_number, start_token, view_token, customer_name, phone, address, total_piastres, "
            "deposit_piastres, status, is_demo, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (number, new_start_token(), secrets.token_urlsafe(24), customer["name"], customer["phone"], customer["address"],
             total, deposit, str(S.AWAITING_CUSTOMER_START), int(settings.shop.demo), now, now),
        )
        order_id = cur.lastrowid
        if external_id:
            conn.execute("INSERT INTO external_orders(external_id, order_id) VALUES (?, ?)", (external_id, order_id))
        write_items(conn, order_id, lines)
        add_audit(conn, order_id, "customer", "order_created", total=format_egp(total), deposit=format_egp(deposit))
        return conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()


def checkout_order(db: Database, settings: Settings, name: str, phone: str, address: str, quantities: dict[str, int]) -> sqlite3.Row:
    """The website's order. The same order sent again within minutes (back button, slow page) returns the first one."""
    customer, lines = validate_checkout(settings.shop, name, phone, address, quantities)
    wanted = sorted((p.sku, q) for p, q in lines)
    since = (utcnow() - timedelta(minutes=3)).isoformat(timespec="seconds")
    for order in db.all("SELECT * FROM orders WHERE phone = ? AND address = ? AND customer_name = ? AND created_at >= ? AND status IN (?, ?) "
                        "ORDER BY id DESC", (customer["phone"], customer["address"], customer["name"], since,
                                             str(S.AWAITING_CUSTOMER_START), str(S.AWAITING_PROOF))):
        if sorted((i["sku"], i["quantity"]) for i in get_items(db, order["id"])) == wanted:
            return order
    return create_order(db, settings, name, phone, address, quantities)


def write_items(conn: sqlite3.Connection, order_id: int, lines: list) -> None:
    for product, qty in lines:
        conn.execute(
            "INSERT INTO order_items(order_id, sku, name, size_ml, size_label, unit_price_piastres, quantity, line_total_piastres) "
            "VALUES (?,?,?,0,?,?,?,?)",
            (order_id, product.sku, product.name_ar, product.size, product.price_piastres, qty, product.price_piastres * qty),
        )


def get_order(db: Database, order_id: int) -> sqlite3.Row | None:
    return db.one("SELECT * FROM orders WHERE id = ?", (order_id,))


def get_items(db: Database, order_id: int) -> list[sqlite3.Row]:
    return db.all("SELECT * FROM order_items WHERE order_id = ? ORDER BY id", (order_id,))


def get_binding(db: Database, order_id: int) -> sqlite3.Row | None:
    return db.one("SELECT * FROM telegram_bindings WHERE order_id = ?", (order_id,))


# --- Telegram binding -------------------------------------------------------

@dataclass
class BindResult:
    status: str                 # bound | already_bound_same_user | bound_to_other_user | invalid_token
    order: sqlite3.Row | None = None


def bind_order(db: Database, token: str, telegram_user_id: int, chat_id: int, username: str | None) -> BindResult:
    if not token or len(token) > 64 or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        return BindResult("invalid_token")
    with db.transaction() as conn:
        order = conn.execute("SELECT * FROM orders WHERE start_token = ?", (token,)).fetchone()
        if order is None:
            return BindResult("invalid_token")
        binding = conn.execute("SELECT * FROM telegram_bindings WHERE order_id = ?", (order["id"],)).fetchone()
        if binding is not None:
            if binding["telegram_user_id"] != telegram_user_id:
                add_audit(conn, order["id"], "customer", "bind_refused_other_user", telegram_user_id=telegram_user_id)
                return BindResult("bound_to_other_user", order)
            _set_active(conn, telegram_user_id, chat_id, order["id"])
            return BindResult("already_bound_same_user", order)
        if order["status"] == S.CANCELLED:
            return BindResult("invalid_token", order)
        conn.execute(
            "INSERT INTO telegram_bindings(order_id, telegram_user_id, chat_id, username, bound_at) VALUES (?,?,?,?,?)",
            (order["id"], telegram_user_id, chat_id, username, now_iso()),
        )
        if order["status"] == S.AWAITING_CUSTOMER_START:
            transition(conn, order["id"], S.AWAITING_PROOF)
        _set_active(conn, telegram_user_id, chat_id, order["id"])
        add_audit(conn, order["id"], "customer", "telegram_bound", telegram_user_id=telegram_user_id,
                  username=username)
        return BindResult("bound", conn.execute("SELECT * FROM orders WHERE id = ?", (order["id"],)).fetchone())


def _set_active(conn: sqlite3.Connection, telegram_user_id: int, chat_id: int, order_id: int | None) -> None:
    conn.execute(
        "INSERT INTO telegram_customers(telegram_user_id, chat_id, active_order_id, updated_at) VALUES (?,?,?,?) "
        "ON CONFLICT(telegram_user_id) DO UPDATE SET chat_id=excluded.chat_id, "
        "active_order_id=excluded.active_order_id, updated_at=excluded.updated_at",
        (telegram_user_id, chat_id, order_id, now_iso()),
    )


def customer_orders(db: Database, telegram_user_id: int) -> list[sqlite3.Row]:
    return db.all(
        "SELECT o.* FROM orders o JOIN telegram_bindings b ON b.order_id = o.id "
        "WHERE b.telegram_user_id = ? ORDER BY o.created_at DESC",
        (telegram_user_id,),
    )


def active_order(db: Database, telegram_user_id: int) -> sqlite3.Row | None:
    return db.one(
        "SELECT o.* FROM telegram_customers c JOIN orders o ON o.id = c.active_order_id "
        "JOIN telegram_bindings b ON b.order_id = o.id AND b.telegram_user_id = c.telegram_user_id "
        "WHERE c.telegram_user_id = ?",
        (telegram_user_id,),
    )


def select_active_order(db: Database, telegram_user_id: int, chat_id: int, order_id: int) -> sqlite3.Row | None:
    """Explicit selection. Only orders bound to this Telegram user can be selected."""
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT o.* FROM orders o JOIN telegram_bindings b ON b.order_id = o.id "
            "WHERE o.id = ? AND b.telegram_user_id = ?", (order_id, telegram_user_id)).fetchone()
        if row is None:
            return None
        _set_active(conn, telegram_user_id, chat_id, order_id)
        add_audit(conn, order_id, "customer", "active_order_selected", telegram_user_id=telegram_user_id)
        return row


def open_orders_count(db: Database, telegram_user_id: int) -> int:
    return sum(1 for o in customer_orders(db, telegram_user_id) if OrderStatus(o["status"]) in OPEN_STATUSES)


# --- Staff decisions --------------------------------------------------------

def _latest_pending_proof(conn: sqlite3.Connection, order_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM payment_proofs WHERE order_id = ? AND review_status = 'PENDING' ORDER BY id DESC LIMIT 1",
        (order_id,),
    ).fetchone()


def _clean_reason(reason: str | None, required: bool) -> str:
    text = " ".join((reason or "").split())
    if required and not 3 <= len(text) <= 300:
        raise ActionRejected("اكتب سبب واضح (من ٣ لـ ٣٠٠ حرف).")
    return text[:300]


def money_received(db: Database, order_id: int) -> int:
    return db.one("SELECT COALESCE(SUM(amount_piastres), 0) AS n FROM received_transfers WHERE order_id = ?", (order_id,))["n"]


def left_to_collect(db: Database, order: sqlite3.Row) -> int:
    """What the courier takes: the total without what was paid, which can be more than the deposit."""
    return left_after(order["total_piastres"], max(money_received(db, order["id"]), order["deposit_piastres"]))


async def staff_confirm_payment(db: Database, notifier: Notifier, order_id: int, *, verified_receipt: bool,
                                staff: str):
    if not verified_receipt:
        raise ActionRejected("لازم تعلّم على خانة: اتأكدت إن التحويل وصل فعلًا في الحساب المستلم.")
    with db.transaction() as conn:
        try:
            transition(conn, order_id, S.CONFIRMED, expected_from={S.NEEDS_REVIEW}, extra_sets={"confirmed_at": now_iso()})
        except InvalidTransition as exc:
            raise ActionRejected(f"مينفعش نأكد الطلب. حالته دلوقتي: {STATUS_LABELS_AR.get(exc.current, exc.current)}.") from exc
        proof = _latest_pending_proof(conn, order_id)
        claim_for_staff(conn, order_id)
        if proof:
            conn.execute("UPDATE payment_proofs SET review_status='ACCEPTED', reviewed_at=? WHERE id=?", (now_iso(), proof["id"]))
        add_audit(conn, order_id, "staff", "payment_confirmed", staff=staff,
                  verified_transfer_received_in_account=True, proof_id=proof["id"] if proof else None)
    return await _notify_customer(db, notifier, order_id, "order_confirmed", lambda o: M.CONFIRMED.format(
        order_number=o["order_number"], remaining=format_egp(left_to_collect(db, o))),
        dedupe_key=f"confirmed:{order_id}")


async def staff_request_replacement(db: Database, notifier: Notifier, order_id: int, *, reason: str, staff: str):
    reason = _clean_reason(reason, required=True)
    with db.transaction() as conn:
        try:
            transition(conn, order_id, S.AWAITING_PROOF, expected_from={S.NEEDS_REVIEW, S.PROCESSING_PROOF},
                       extra_sets={"needs_staff_contact": 0})
        except InvalidTransition as exc:
            raise ActionRejected(f"مينفعش نطلب صورة جديدة. حالة الطلب دلوقتي: {STATUS_LABELS_AR.get(exc.current, exc.current)}.") from exc
        proof = _latest_pending_proof(conn, order_id)
        if proof:
            conn.execute("UPDATE payment_proofs SET review_status='REPLACEMENT_REQUESTED', review_reason=?, reviewed_at=? "
                         "WHERE id=?", (reason, now_iso(), proof["id"]))
        add_audit(conn, order_id, "staff", "replacement_requested", staff=staff, reason=reason,
                  proof_id=proof["id"] if proof else None)
        key_suffix = proof["id"] if proof else now_iso()
    return await _notify_customer(db, notifier, order_id, "replacement_requested", lambda o: M.REPLACEMENT_REQUESTED.format(
        order_number=o["order_number"], reason=escape(reason)), dedupe_key=f"replace:{order_id}:{key_suffix}")


async def staff_reject_proof(db: Database, notifier: Notifier, order_id: int, *, reason: str, staff: str):
    """Rejects the proof only. The order is NOT cancelled and payment is NOT marked received."""
    reason = _clean_reason(reason, required=True)
    with db.transaction() as conn:
        proof = _latest_pending_proof(conn, order_id)
        if proof is None:
            raise ActionRejected("مفيش صورة تحويل معلّقة للمراجعة.")
        try:
            transition(conn, order_id, S.AWAITING_PROOF, expected_from={S.NEEDS_REVIEW, S.PROCESSING_PROOF})
        except InvalidTransition as exc:
            raise ActionRejected(f"مينفعش نرفض الصورة. حالة الطلب دلوقتي: {STATUS_LABELS_AR.get(exc.current, exc.current)}.") from exc
        conn.execute("UPDATE payment_proofs SET review_status='REJECTED', review_reason=?, reviewed_at=? WHERE id=?",
                     (reason, now_iso(), proof["id"]))
        conn.execute("UPDATE orders SET failed_attempts = failed_attempts + 1 WHERE id = ?", (order_id,))
        add_audit(conn, order_id, "staff", "proof_rejected", staff=staff, reason=reason, proof_id=proof["id"])
    return await _notify_customer(db, notifier, order_id, "proof_rejected", lambda o: M.PROOF_REJECTED.format(
        order_number=o["order_number"], reason=escape(reason)), dedupe_key=f"rejected:{proof['id']}")


async def staff_cancel_order(db: Database, notifier: Notifier, order_id: int, *, reason: str, confirmed: bool,
                             staff: str):
    if not confirmed:
        raise ActionRejected("لازم تعلّم على خانة تأكيد الإلغاء.")
    reason = _clean_reason(reason, required=False)
    with db.transaction() as conn:
        try:
            transition(conn, order_id, S.CANCELLED, extra_sets={"cancelled_at": now_iso()})
        except InvalidTransition as exc:
            raise ActionRejected(f"مينفعش الطلب يتلغي. حالته دلوقتي: {STATUS_LABELS_AR.get(exc.current, exc.current)}.") from exc
        add_audit(conn, order_id, "staff", "order_cancelled", staff=staff, reason=reason)
    return await _notify_customer(db, notifier, order_id, "order_cancelled", lambda o: M.CANCELLED.format(
        order_number=o["order_number"], reason_part=f"\nالسبب: {escape(reason)}" if reason else ""),
        dedupe_key=f"cancelled:{order_id}")


async def _notify_customer(db: Database, notifier: Notifier, order_id: int, kind: str, render, *, dedupe_key: str):
    binding = get_binding(db, order_id)
    order = get_order(db, order_id)
    if binding is None or order is None:
        return None  # customer never opened Telegram; nothing to send
    return await notifier.notify(order_id, binding["chat_id"], kind, render(order), dedupe_key=dedupe_key)
