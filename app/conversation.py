"""What the bot does with a customer's message, whichever app it came from.

`user` has an `id` and a `username`; `chat` has an `id`, `send_message`, `send_photo` and `send_action`, as Telegram's own
objects do. bot.py and whatsapp_chat.py each turn their messages into these calls.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatAction, ParseMode
from telegram.error import TelegramError

from . import messages_ar as M
from . import orders as O
from . import payments as P
from . import rule_chat
from .ai_chat import AiUnavailable, ClaudeBrain
from .analysis import ScreenshotAnalyzer
from .assistant import MAX_TEXT, CustomerTools, Pending
from .config import Settings
from .db import Database, on_whatsapp
from .local_ai import LocalBrain
from .money import format_egp
from .notifier import Notifier
from .proofs import add_typed_reference, handle_proof_upload
from .staff_chat import PREFIX as STAFF_BUTTON
from .staff_chat import on_staff_button
from .states import STATUS_LABELS_AR, OrderStatus

log = logging.getLogger(__name__)


@dataclass
class BotDeps:
    db: Database
    settings: Settings
    analyzer: ScreenshotAnalyzer
    notifier: Notifier
    brain: ClaudeBrain | LocalBrain | None = None
    locks: dict = field(default_factory=lambda: defaultdict(asyncio.Lock))  # one reply at a time per customer


def channel(user_id: int) -> str:
    return "واتساب" if on_whatsapp(user_id) else "تيليجرام"


def main_keyboard(order_id: int | None, pay_link: str = "") -> InlineKeyboardMarkup:
    row = []
    if order_id is not None:
        row.append(InlineKeyboardButton(M.BUTTON_STATUS, callback_data=f"status:{order_id}"))
    row.append(InlineKeyboardButton(M.BUTTON_ORDERS, callback_data="orders"))
    return InlineKeyboardMarkup([[InlineKeyboardButton(M.BUTTON_PAY, url=pay_link)], row] if pay_link else [row])


def _keyboard(deps: BotDeps, order) -> InlineKeyboardMarkup:
    """With the InstaPay button while the order still waits for its deposit."""
    if order is None:
        return main_keyboard(None)
    waiting = deps.db.one("SELECT status FROM orders WHERE id = ?", (order["id"],))["status"] == OrderStatus.AWAITING_PROOF
    return main_keyboard(order["id"], deps.settings.shop.pay_link if waiting and not deps.settings.kashier_on else "")


async def _send_qr(deps: BotDeps, chat, order) -> None:
    shop = deps.settings.shop
    if not shop.pay_qr or deps.settings.kashier_on or order["status"] != OrderStatus.AWAITING_PROOF:
        return
    try:
        await chat.send_photo(shop.pay_qr.read_bytes(), parse_mode=ParseMode.HTML,
                              caption=M.QR_CAPTION.format(deposit=format_egp(max(order["deposit_piastres"] - O.money_received(deps.db, order["id"]), 0))))
    except (TelegramError, OSError) as exc:  # the button in the message before it is enough to pay
        log.warning("The QR picture was not sent (%s)", type(exc).__name__)


async def on_start(deps: BotDeps, user, chat, token: str) -> None:
    """The customer came from the order page. An empty token means they found the chat by themselves."""
    if not token:
        await chat.send_message(M.START_WITHOUT_ORDER.format(shop=deps.settings.shop.name, channel=channel(user.id)),
                                reply_markup=main_keyboard(None))
        return
    result = O.bind_order(deps.db, token, user.id, chat.id, user.username)
    if result.status == "invalid_token":
        await chat.send_message(M.INVALID_LINK)
        return
    if result.status == "bound_to_other_user":
        await chat.send_message(M.BOUND_TO_OTHER_USER.format(channel=channel(user.id)))
        return
    order = result.order
    items = O.get_items(deps.db, order["id"])
    text = M.welcome(order, items, deps.settings, O.money_received(deps.db, order["id"]))
    if result.status == "already_bound_same_user":
        text = M.ALREADY_BOUND_SAME_USER + "\n\n" + text + "\n\n" + P.status_line(deps.db, deps.settings, order)
    await deps.notifier.notify(order["id"], chat.id, "welcome" if result.status == "bound" else "welcome_again",
                               text, reply_markup=_keyboard(deps, order))
    await _send_qr(deps, chat, order)


async def refuse_file(deps: BotDeps, chat) -> None:
    await chat.send_message(M.UNSUPPORTED_FILE.format(max_mb=deps.settings.max_upload_bytes // (1024 * 1024)), parse_mode=ParseMode.HTML)


async def on_picture(deps: BotDeps, user, chat, get_image: Callable[[], Awaitable[bytes]]) -> None:
    """The picture is fetched only when there is an order to put it on."""
    order = O.active_order(deps.db, user.id)
    if order is None:
        await send_order_picker(deps, chat, user.id, M.NO_ACTIVE_ORDER)
        return
    # Never guess: if the selected order cannot take a proof but another open order could,
    # ask the customer to choose instead of attaching the screenshot anywhere.
    if order["status"] != OrderStatus.AWAITING_PROOF:
        others = [o for o in O.customer_orders(deps.db, user.id)
                  if o["id"] != order["id"] and o["status"] == OrderStatus.AWAITING_PROOF]
        if others:
            await send_order_picker(deps, chat, user.id,
                                    f"الطلب المختار ({order['order_number']}) مش مستني صورة دلوقتي. " + M.CHOOSE_ORDER)
            return
    await handle_proof_upload(
        deps.db, deps.settings, deps.analyzer, deps.notifier,
        order_id=order["id"], telegram_user_id=user.id, chat_id=chat.id, image_bytes=await get_image(),
        reply_markup=_keyboard(deps, order),
    )


async def on_anything_else(deps: BotDeps, user, chat) -> None:
    order = O.active_order(deps.db, user.id)
    hint = M.ACTIVE_ORDER_HINT.format(order_number=order["order_number"]) if order else ""
    await chat.send_message(M.HELP + hint, reply_markup=_keyboard(deps, order))


def _tools(deps: BotDeps, user, chat) -> CustomerTools:
    return CustomerTools(deps.db, deps.settings, deps.notifier, user.id, chat.id, user.username)


def _change_keyboard(pending: Pending) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(M.BUTTON_YES, callback_data=f"do:{pending.id}"),
                                  InlineKeyboardButton(M.BUTTON_NO, callback_data=f"no:{pending.id}")]])


async def _typed_reference(deps: BotDeps, order, text: str) -> str | None:
    if order is None or deps.settings.kashier_on:
        return None
    return await add_typed_reference(deps.db, deps.settings, deps.notifier, order["id"], text)


async def on_text(deps: BotDeps, user, chat, text: str) -> None:
    """The conversation: the AI when it is set up and reachable, the built-in rules otherwise."""
    text = text.strip()[:MAX_TEXT]
    if rule_chat.simplify(text) == rule_chat.simplify(M.BUTTON_ORDERS):  # the button's name, typed
        await send_order_picker(deps, chat, user.id, M.CHOOSE_ORDER)
        return
    async with deps.locks[user.id]:
        tools = _tools(deps, user, chat)
        before = tools.pending()
        address = P.payer_address(text) if deps.settings.kashier_on else None
        # A payment address never goes into the history that the AI reads.
        tools.log_message("user", "customer", P.ADDRESS.sub("[عنوان إنستا باي]", text) if deps.settings.kashier_on else text)
        source, reply = "rules", ""
        if before and rule_chat.YES.match(rule_chat.simplify(text)):  # the customer's own yes, not the AI's reading of it
            reply = await tools.apply_pending(before.id)
        elif (typed := await _typed_reference(deps, tools.active(), text)) is not None:
            reply = typed
        elif address:  # money is handled by the app, never by the AI
            reply = await tools.pay_from(address)
        else:
            if deps.brain and tools.ai_replies_today() < deps.settings.chat_daily_limit:
                try:
                    await chat.send_action(ChatAction.TYPING)
                    reply, source = await deps.brain.answer(tools, text), "ai"
                except AiUnavailable as exc:
                    log.warning("AI reply not used (%s); answering from the built-in rules", exc)
                except TelegramError as exc:
                    log.warning("Telegram: %s", type(exc).__name__)
            if source == "rules":
                reply = await rule_chat.answer(tools, text)
        after = tools.pending()
        order = tools.active()
        changed = after and (before is None or after.id != before.id)
        if reply:
            tools.log_message("assistant", source, reply)
            await chat.send_message(reply, reply_markup=None if changed else _keyboard(deps, order))
        if changed:
            question = M.CONFIRM_CHANGE.format(summary=after.summary)
            tools.log_message("assistant", "rules", question)
            await chat.send_message(question, reply_markup=_change_keyboard(after))


async def show_status(deps: BotDeps, user, chat) -> None:
    order = O.active_order(deps.db, user.id)
    if order is None:
        await send_order_picker(deps, chat, user.id, M.NO_ACTIVE_ORDER)
        return
    await chat.send_message(_status_text(deps, order), parse_mode=ParseMode.HTML, reply_markup=_keyboard(deps, order))


async def on_button(deps: BotDeps, user, chat, data: str) -> None:
    if data.startswith(STAFF_BUTTON):
        await on_staff_button(deps.db, deps.settings, deps.notifier, chat, data)
        return
    if data == "orders":
        await send_order_picker(deps, chat, user.id, M.CHOOSE_ORDER)
        return
    kind, _, raw_id = data.partition(":")
    if not raw_id.isdigit():
        return
    order_id = int(raw_id)
    if kind in ("do", "no"):
        async with deps.locks[user.id]:
            tools = _tools(deps, user, chat)
            pending = tools.pending()
            if kind == "do":
                reply = await tools.apply_pending(order_id)
            elif pending and pending.id == order_id:
                tools.drop_pending()
                reply = "تمام، سبته زي ما هو من غير أي تغيير. 👌"
            else:
                reply = ""
            if reply:
                tools.log_message("assistant", "rules", reply)
                order = tools.active()
                await chat.send_message(reply, reply_markup=_keyboard(deps, order))
        return
    if kind == "select":
        order = O.select_active_order(deps.db, user.id, chat.id, order_id)
        if order is None:
            await chat.send_message(M.NO_ACTIVE_ORDER)
            return
        await chat.send_message(M.ACTIVE_ORDER_SET.format(order_number=order["order_number"]),
                                reply_markup=main_keyboard(order_id))
    elif kind == "status":
        # Only show orders that belong to this customer.
        order = next((o for o in O.customer_orders(deps.db, user.id) if o["id"] == order_id), None)
        if order is None:
            await chat.send_message(M.NO_ACTIVE_ORDER)
            return
        await chat.send_message(_status_text(deps, order), parse_mode=ParseMode.HTML, reply_markup=main_keyboard(order_id))


def _status_text(deps: BotDeps, order) -> str:
    items = O.get_items(deps.db, order["id"])
    return M.order_summary(order, items, deps.settings, O.money_received(deps.db, order["id"])) + "\n\n📍 " + P.status_line(deps.db, deps.settings, order)


async def send_order_picker(deps: BotDeps, chat, user_id: int, intro: str) -> None:
    orders = O.customer_orders(deps.db, user_id)
    if not orders:
        await chat.send_message(M.START_WITHOUT_ORDER.format(shop=deps.settings.shop.name, channel=channel(user_id)))
        return
    active = O.active_order(deps.db, user_id)
    buttons = []
    for o in orders[:10]:
        mark = "✅ " if active and active["id"] == o["id"] else ""
        label = f"{mark}{o['order_number']} — {STATUS_LABELS_AR[OrderStatus(o['status'])]} — {format_egp(o['total_piastres'])}"
        buttons.append([InlineKeyboardButton(label, callback_data=f"select:{o['id']}")])
    await chat.send_message(intro, reply_markup=InlineKeyboardMarkup(buttons))
