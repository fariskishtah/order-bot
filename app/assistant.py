"""What the chat assistant may do for a customer, whichever brain is talking (Claude or the built-in rules).

Every limit is enforced here, not in the prompt:
- a customer only ever reaches their own orders;
- a change is only prepared; it happens when the customer agrees to the exact summary shown;
- nothing here can mark a payment as received or confirm an order.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import timedelta
from html import escape

from . import messages_ar as M
from . import orders as O
from . import payments as P
from .config import Settings
from .db import Database, add_audit, now_iso, on_whatsapp, utcnow
from .money import format_egp
from .notifier import Notifier
from .states import InvalidTransition, OrderStatus, transition

log = logging.getLogger(__name__)
S = OrderStatus
PENDING_MINUTES = 60
MAX_OPEN_ORDERS = 3
MAX_TEXT = 1000


@dataclass
class Pending:
    id: int
    kind: str
    summary: str


class NotAllowed(Exception):
    """The message is safe to pass on to the customer."""


class CustomerTools:
    def __init__(self, db: Database, settings: Settings, notifier: Notifier, user_id: int, chat_id: int,
                 username: str | None = None):
        self.db, self.settings, self.notifier = db, settings, notifier
        self.user_id, self.chat_id, self.username = user_id, chat_id, username

    # --- reading ----------------------------------------------------------

    def orders(self) -> list[sqlite3.Row]:
        return O.customer_orders(self.db, self.user_id)

    def active(self) -> sqlite3.Row | None:
        return O.active_order(self.db, self.user_id) or next(iter(self.orders()), None)

    def _own(self, order_number: str) -> sqlite3.Row:
        order = next((o for o in self.orders() if o["order_number"] == order_number.strip().upper()), None)
        if order is None:
            raise NotAllowed("مفيش طلب بالرقم ده مربوط بحسابك.")
        return order

    def status_line(self, order: sqlite3.Row) -> str:
        return P.status_line(self.db, self.settings, order)

    async def pay_from(self, address: str) -> str:
        """The customer typed their InstaPay address: send the request for the active order's deposit."""
        order = self.active()
        if order is None:
            return M.START_WITHOUT_ORDER.format(shop=self.settings.shop.name)
        result = await P.request_payment(self.db, self.settings, order["id"], address)
        if result.outcome == "too_many":
            await self.contact_staff("طلب الدفع فشل كذا مرة")
            return M.STAFF_ASSIST
        return P.reply_to_customer(result, O.get_order(self.db, order["id"]), address)

    def _proofs(self, order_id: int) -> int:
        return self.db.one("SELECT COUNT(*) AS n FROM payment_proofs WHERE order_id = ?", (order_id,))["n"]

    def _part_paid(self, order) -> dict:
        """Only while a part of the deposit is missing, so the chat never asks for the whole of it again."""
        paid = O.money_received(self.db, order["id"])
        if not 0 < paid < order["deposit_piastres"] or order["status"] in (OrderStatus.CONFIRMED, OrderStatus.CANCELLED):
            return {}
        return {"deposit_received": format_egp(paid), "deposit_still_missing": format_egp(order["deposit_piastres"] - paid)}

    def brief(self) -> list[dict]:
        """Facts written by this app only: no customer-typed text, so it is safe in an operator message."""
        return [{"order_number": o["order_number"], "status": self.status_line(o),
                 "total": format_egp(o["total_piastres"]), "deposit": format_egp(o["deposit_piastres"]),
                 "transfer_screenshots_received": self._proofs(o["id"]),
                 "items": [f"{i['name']} {i['size_label']} x{i['quantity']} (sku {i['sku']})" for i in O.get_items(self.db, o["id"])],
                 **self._part_paid(o)}
                for o in self.orders()[:5]]

    def order_details(self, order_number: str) -> dict:
        o = self._own(order_number)
        return {"order_number": o["order_number"], "name": o["customer_name"], "phone": o["phone"], "address": o["address"],
                "status": self.status_line(o), "remaining_on_delivery": format_egp(O.left_to_collect(self.db, o)), **self._part_paid(o)}

    # --- preparing a change -------------------------------------------------

    def pending(self) -> Pending | None:
        oldest = (utcnow() - timedelta(minutes=PENDING_MINUTES)).isoformat(timespec="seconds")
        row = self.db.one("SELECT * FROM pending_actions WHERE telegram_user_id = ? AND status = 'waiting' AND created_at >= ? "
                          "ORDER BY id DESC LIMIT 1", (self.user_id, oldest))
        return Pending(row["id"], row["kind"], row["summary"]) if row else None

    def _prepare(self, kind: str, order_id: int | None, payload: dict, summary: str) -> Pending:
        with self.db.transaction() as conn:
            conn.execute("UPDATE pending_actions SET status='dropped' WHERE telegram_user_id=? AND status='waiting'", (self.user_id,))
            cur = conn.execute("INSERT INTO pending_actions(telegram_user_id, order_id, kind, payload, summary, created_at) "
                               "VALUES (?,?,?,?,?,?)", (self.user_id, order_id, kind, json.dumps(payload, ensure_ascii=False), summary, now_iso()))
        return Pending(cur.lastrowid, kind, summary)

    def drop_pending(self) -> bool:
        with self.db.transaction() as conn:
            return conn.execute("UPDATE pending_actions SET status='dropped' WHERE telegram_user_id=? AND status='waiting'",
                                (self.user_id,)).rowcount > 0

    def _check(self, kind: str, order: sqlite3.Row) -> None:
        """Checked when a change is prepared and again when it is applied."""
        status = order["status"]
        if status == S.CANCELLED:
            raise NotAllowed("الطلب ده ملغي بالفعل.")
        if kind == "address":
            if status == S.CONFIRMED:
                raise NotAllowed("الطلب اتأكد خلاص، فتغيير العنوان لازم يتم مع الفريق.")
        elif P.open_request(self.db, order["id"]):
            raise NotAllowed("في طلب دفع شغال على الطلب ده، فالتعديل أو الإلغاء لازم يتم مع الفريق علشان فلوسك.")
        elif status not in (S.AWAITING_CUSTOMER_START, S.AWAITING_PROOF) or self._proofs(order["id"]):
            raise NotAllowed("في تحويل اتبعت على الطلب ده، فالتعديل أو الإلغاء لازم يتم مع الفريق علشان فلوسك.")

    def prepare_cancel(self, order_number: str) -> Pending:
        order = self._own(order_number)
        self._check("cancel", order)
        return self._prepare("cancel", order["id"], {}, f"إلغاء الطلب {order['order_number']} بالكامل.")

    def prepare_address(self, order_number: str, address: str) -> Pending:
        order = self._own(order_number)
        self._check("address", order)
        address = " ".join(address.split())
        if not 8 <= len(address) <= 300:
            raise NotAllowed("اكتب العنوان الجديد بالتفصيل (المنطقة والشارع ورقم العمارة).")
        return self._prepare("address", order["id"], {"address": address},
                             f"تغيير عنوان الطلب {order['order_number']} لـ:\n{address}")

    def _priced(self, items: list[dict]) -> tuple[dict, list, int]:
        quantities: dict[str, int] = {}
        for item in items:
            if item["sku"] not in self.settings.shop.by_sku:
                raise NotAllowed("في منتج مش موجود عندنا.")
            quantities[item["sku"]] = quantities.get(item["sku"], 0) + int(item["quantity"])
        try:
            lines = O.pick_products(self.settings.shop, quantities)
        except O.ValidationFailed as exc:
            raise NotAllowed(str(exc)) from exc
        return quantities, lines, sum(p.price_piastres * q for p, q in lines)

    @staticmethod
    def _lines_text(lines: list) -> str:
        return "\n".join(f"• {p.name_ar}{f' ({p.size})' if p.size else ''} × {q}" for p, q in lines)

    def prepare_items(self, order_number: str, items: list[dict]) -> Pending:
        order = self._own(order_number)
        self._check("items", order)
        quantities, lines, total = self._priced(items)
        return self._prepare("items", order["id"], {"items": quantities}, f"الطلب {order['order_number']} هيبقى:\n"
                             f"{self._lines_text(lines)}\nالإجمالي الجديد: {format_egp(total)}")

    def prepare_new_order(self, name: str, phone: str, address: str, items: list[dict]) -> Pending:
        if O.open_orders_count(self.db, self.user_id) >= MAX_OPEN_ORDERS:
            raise NotAllowed("عندك كذا طلب مفتوح. كمّل واحد منهم الأول، أو كلّم الفريق.")
        quantities, lines, total = self._priced(items)
        try:
            customer, _ = O.validate_checkout(self.settings.shop, name, phone, address, quantities)
        except O.ValidationFailed as exc:
            raise NotAllowed(str(exc)) from exc
        return self._prepare("new_order", None, {**customer, "items": quantities},
                             f"طلب جديد باسم {customer['name']}:\n{self._lines_text(lines)}\nالإجمالي: {format_egp(total)}\n"
                             f"الموبايل: {customer['phone']}\nالعنوان: {customer['address']}")

    # --- applying it, only after the customer agrees --------------------------

    async def apply_pending(self, action_id: int) -> str:
        """Returns the text for the customer. An empty string means the message was already sent."""
        current = self.pending()
        if current is None or current.id != action_id:
            return "التعديل ده اتنفذ أو وقته انتهى. لو لسه عايزه، اكتبلي تاني."
        row = self.db.one("SELECT * FROM pending_actions WHERE id = ? AND telegram_user_id = ?", (action_id, self.user_id))
        payload = json.loads(row["payload"])
        if row["kind"] == "new_order":
            return await self._create_order(row, payload)
        try:
            with self.db.transaction() as conn:
                self._claim(conn, action_id)
                order = conn.execute("SELECT * FROM orders WHERE id = ?", (row["order_id"],)).fetchone()
                self._check(row["kind"], order)
                if row["kind"] == "cancel":
                    transition(conn, order["id"], S.CANCELLED, extra_sets={"cancelled_at": now_iso()})
                elif row["kind"] == "address":
                    conn.execute("UPDATE orders SET address = ?, updated_at = ? WHERE id = ?", (payload["address"], now_iso(), order["id"]))
                else:
                    lines = O.pick_products(self.settings.shop, payload["items"])
                    total = sum(p.price_piastres * q for p, q in lines)
                    conn.execute("DELETE FROM order_items WHERE order_id = ?", (order["id"],))
                    O.write_items(conn, order["id"], lines)
                    conn.execute("UPDATE orders SET total_piastres = ?, deposit_piastres = ?, updated_at = ? WHERE id = ?",
                                 (total, min(self.settings.deposit_piastres, total), now_iso(), order["id"]))
                add_audit(conn, order["id"], "customer", f"chat_{row['kind']}", old_address=order["address"] if row["kind"] == "address" else None,
                          old_total=format_egp(order["total_piastres"]))
        except (NotAllowed, O.ValidationFailed) as exc:
            return str(exc)
        except InvalidTransition:
            return "حالة الطلب اتغيرت، فمش هينفع ننفذ التعديل ده. كلّم الفريق وهيساعدك."
        if row["kind"] == "cancel":
            return M.CANCELLED.format(order_number=order["order_number"], reason_part="")
        fresh = O.get_order(self.db, order["id"])
        if row["kind"] == "address":
            return f"تمام، اتعدل ✅\nطلب {fresh['order_number']} هيتوصل على:\n{fresh['address']}"
        return "تمام، اتعدل ✅\n\n" + re.sub(r"</?b>", "", M.order_summary(fresh, O.get_items(self.db, fresh["id"]), self.settings, O.money_received(self.db, fresh["id"])))

    @staticmethod
    def _claim(conn: sqlite3.Connection, action_id: int) -> None:
        if conn.execute("UPDATE pending_actions SET status='done' WHERE id=? AND status='waiting'", (action_id,)).rowcount != 1:
            raise NotAllowed("التعديل ده اتنفذ خلاص.")

    async def _create_order(self, row: sqlite3.Row, payload: dict) -> str:
        try:
            with self.db.transaction() as conn:
                self._claim(conn, row["id"])
            order = O.create_order(self.db, self.settings, payload["name"], payload["phone"], payload["address"], payload["items"],
                                   external_id=f"chat-{self.user_id}-{row['id']}")
        except (NotAllowed, O.ValidationFailed) as exc:
            return str(exc)
        except O.DuplicateOrder as exc:
            order = exc.order
        bound = O.bind_order(self.db, order["start_token"], self.user_id, self.chat_id, self.username).order
        await self.notifier.notify(order["id"], self.chat_id, "welcome",
                                   M.welcome(bound, O.get_items(self.db, order["id"]), self.settings), dedupe_key=f"chat_welcome:{order['id']}")
        return ""

    # --- staff ----------------------------------------------------------------

    async def contact_staff(self, reason: str) -> dict:
        order = self.active()
        if order is not None:
            with self.db.transaction() as conn:
                conn.execute("UPDATE orders SET needs_staff_contact = 1 WHERE id = ?", (order["id"],))
                add_audit(conn, order["id"], "customer", "staff_requested", reason=reason[:300])
        told = False
        if self.settings.staff_chat_id:
            last = self.db.all("SELECT role, text FROM chat_messages WHERE telegram_user_id = ? ORDER BY id DESC LIMIT 6", (self.user_id,))
            talk = "\n".join(("العميل: " if m["role"] == "user" else "البوت: ") + m["text"][:200] for m in reversed(last))
            who = f"طلب {order['order_number']}\n{order['customer_name']} — {order['phone']}" if order else "عميل من غير طلب"
            if on_whatsapp(self.user_id):
                person = self.db.one("SELECT phone FROM wa_people WHERE id = ?", (self.user_id,))
                who += f"\nواتساب: +{person['phone']}" if person and person["phone"] else "\nواتساب (رقمه مخفي)"
            if self.username:
                who += f"\n@{self.username}"
            outcome = await self.notifier.notify(
                order["id"] if order else None, self.settings.staff_chat_id, "staff_handoff",
                M.STAFF_HANDOFF.format(who=escape(who), reason=escape(reason[:300]), talk=escape(talk)),
                dedupe_key=f"handoff:{self.user_id}:{utcnow():%Y%m%d%H}")  # at most one alert an hour per customer
            told = outcome.status in ("sent", "duplicate_skipped")
        return {"staff_told": told or order is not None}

    # --- conversation log -------------------------------------------------------

    def log_message(self, role: str, source: str, text: str) -> None:
        order = self.active()
        with self.db.transaction() as conn:
            conn.execute("INSERT INTO chat_messages(telegram_user_id, order_id, role, source, text, created_at) VALUES (?,?,?,?,?,?)",
                         (self.user_id, order["id"] if order else None, role, source, text, now_iso()))

    def history(self, limit: int = 20) -> list[dict]:
        rows = self.db.all("SELECT role, text FROM chat_messages WHERE telegram_user_id = ? ORDER BY id DESC LIMIT ?", (self.user_id, limit))
        messages = [{"role": r["role"], "content": r["text"]} for r in reversed(rows)]
        while messages and messages[0]["role"] != "user":
            messages.pop(0)
        return messages

    def ai_replies_today(self) -> int:
        since = (utcnow() - timedelta(days=1)).isoformat(timespec="seconds")
        return self.db.one("SELECT COUNT(*) AS n FROM chat_messages WHERE telegram_user_id = ? AND source = 'ai' AND created_at >= ?",
                           (self.user_id, since))["n"]
