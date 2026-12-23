"""Buttons for staff in Telegram, so an order can be settled from a phone in one or two taps."""

from __future__ import annotations

import sqlite3
from html import escape

from telegram import InlineKeyboardButton as Button
from telegram import InlineKeyboardMarkup

from . import messages_ar as M
from . import orders as O
from .config import Settings
from .db import Database
from .matching import still_due
from .money import format_egp
from .notifier import Notifier
from .settlement import staff_accept_transfer

PREFIX = "staff:"


def review_card(settings: Settings, order: sqlite3.Row, reason: str, due: int) -> tuple[str, InlineKeyboardMarkup]:
    deposit, came = format_egp(order["deposit_piastres"]), order["deposit_piastres"] - due
    if came > 0:
        deposit += M.STAFF_PART_CAME.format(received=format_egp(came), due=format_egp(due))
    text = M.STAFF_ALERT.format(order_number=order["order_number"], total=format_egp(order["total_piastres"]),
                                deposit=deposit, reason=M.STAFF_REASONS.get(reason, M.STAFF_REASONS["uncertain"]),
                                link=escape(f"{settings.base_url}/admin/orders/{order['id']}"))
    return text, _review_buttons(order["id"])


def _review_buttons(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[Button(M.STAFF_BUTTON_ARRIVED, callback_data=f"{PREFIX}ask:{order_id}")],
                                 [Button(M.STAFF_BUTTON_PICTURE, callback_data=f"{PREFIX}pic:{order_id}"),
                                  Button(M.STAFF_BUTTON_ANOTHER, callback_data=f"{PREFIX}new:{order_id}")]])


def money_buttons(transfer_id: int, orders: list[sqlite3.Row]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[Button(M.STAFF_BUTTON_BELONGS.format(order_number=o["order_number"]),
                                         callback_data=f"{PREFIX}money:{o['id']}:{transfer_id}")] for o in orders])


async def on_staff_button(db: Database, settings: Settings, notifier: Notifier, chat, data: str) -> None:
    """Only the staff chat may press these; everyone in that chat is staff."""
    if not settings.staff_chat_id or chat.id != settings.staff_chat_id:
        return
    action, *numbers = data.removeprefix(PREFIX).split(":")
    if not numbers or not all(n.isdigit() for n in numbers):
        return
    order_id = int(numbers[0])
    order = O.get_order(db, order_id)
    if order is None:
        return
    number, who = order["order_number"], "telegram"
    try:
        if action == "ask":
            with db.connect() as conn:
                due = still_due(conn, order)
            await chat.send_message(M.STAFF_ARE_YOU_SURE.format(order_number=number, deposit=format_egp(due)),
                                    reply_markup=InlineKeyboardMarkup([[Button(M.STAFF_BUTTON_SURE, callback_data=f"{PREFIX}yes:{order_id}")]]))
        elif action == "yes":
            await O.staff_confirm_payment(db, notifier, order_id, verified_receipt=True, staff=who)
            await chat.send_message(M.STAFF_DONE.format(order_number=number))
        elif action == "new":
            await O.staff_request_replacement(db, notifier, order_id, reason=M.STAFF_ANOTHER_REASON, staff=who)
            await chat.send_message(M.STAFF_ASKED.format(order_number=number))
        elif action == "pic":
            proof = db.one("SELECT stored_filename FROM payment_proofs WHERE order_id = ? ORDER BY id DESC LIMIT 1", (order_id,))
            file = settings.uploads_dir / proof["stored_filename"] if proof else None
            if file and file.is_file():
                await chat.send_photo(file.read_bytes(), caption=number)
            else:
                await chat.send_message(M.STAFF_NO_PICTURE)
        elif action == "money" and len(numbers) == 2:
            result = await staff_accept_transfer(db, settings, notifier, order_id, int(numbers[1]), staff=who)
            await chat.send_message(M.STAFF_MONEY_RESULTS[result].format(order_number=number))
    except O.ActionRejected as exc:
        await chat.send_message(str(exc))
