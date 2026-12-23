"""Several transfers for one deposit, who sent them, and what happens when nobody answers."""
from dataclasses import replace
from datetime import timedelta

import pytest

from app import messages_ar as M
from app import orders as O
from app.automation import automation_since, run_digest, run_expiry, run_staff_alerts
from app.config import load_settings
from app.db import utcnow
from app.money import format_egp
from app.names import is_customer, matches_customer, same_person
from app.proofs import handle_proof_upload, recover_stuck
from app.settlement import parse_bank_sms, record_transfer, settle, staff_accept_transfer
from app.states import OrderStatus as S

from .conftest import make_png, new_bound_order
from .test_automation import later
from .test_matching import HIDDEN, auto  # noqa: F401
from .test_proofs import matching
from .test_settlement import RealReader, send_screenshot, status

PAYER = "منى سعيد فؤاد حسن"
OTHER = "كريم عادل نبيل"
STAFF = 999


def pay(db, egp, ref, sender=PAYER, at=None):
    return record_transfer(db, reference=ref, amount_piastres=round(egp * 100), received_at=(at or utcnow()).isoformat(), sender_name=sender)


async def photo(db, settings, notifier, order, user=111, **kw):
    await handle_proof_upload(db, settings, RealReader(matching(**kw)), notifier, order_id=order, telegram_user_id=user, chat_id=user,
                              image_bytes=make_png())


def said(sender, words, chat=111):
    return [t for c, t in sender.sent if c == chat and words in t]


# --- names ---

def test_sender_name_is_read_from_the_bank_message():
    sms = f"تم إضافة تحويل لحظي لبطاقتكم xxxx1234 بمبلغ 4.00 جم من {PAYER} رقم مرجعي 613301756820 يوم 22-12-2026 الساعة 18:09"
    assert parse_bank_sms(sms)["sender_name"] == PAYER


def test_only_three_equal_names_say_who_paid():
    assert is_customer(PAYER, "منى سعيد حسن") and is_customer(PAYER, "منى سعيد فؤاد")
    for customer in ("منى سعيد", "منى حسن سعيد", "منى سعيد شريف", "سعيد فؤاد حسن", ""):
        assert not is_customer(PAYER, customer)


def test_names():
    assert same_person("أحمد على", "احمد علي") and not same_person("", "") and not same_person("MONA D****", "MONA D****") and not same_person("احمد علي", "احمد علي حسن")
    assert matches_customer(PAYER, "منى سعيد") and matches_customer("MONA SAID FOUAD", "Mona Said")
    assert not matches_customer(PAYER, "منى") and not matches_customer("سعيد فؤاد حسن", "منى سعيد فؤاد") and not matches_customer(PAYER, "")


# --- 4 + 1 ---

@pytest.mark.parametrize("parts", [(40, 60), (40, 30, 30), (99, 1)])
async def test_transfers_from_one_person_within_minutes_are_added_up(db, auto, notifier, sender, parts):
    order = await send_screenshot(db, auto, notifier, amount_egp=parts[0], ref="700000000000")
    for n, egp in enumerate(parts):
        assert status(db, order) != S.CONFIRMED
        pay(db, egp, f"70000000000{n}", at=later(minutes=n))
        await settle(db, auto, notifier)
    assert status(db, order) == S.CONFIRMED
    assert len(said(sender, "تم تأكيد طلبك")) == 1


async def test_everything_arrived_before_the_only_photo(db, auto, notifier, sender):
    new = new_bound_order(db, auto)["id"]
    pay(db, 40, "700000000001"), pay(db, 60, "700000000002")
    await photo(db, auto, notifier, new, amount_egp=40, **HIDDEN)
    assert status(db, new) == S.CONFIRMED
    assert not said(sender, "فاضل")  # no "still missing" when nothing is


async def test_two_equal_halves_with_hidden_references(db, auto, notifier):
    pay(db, 50, "700000000001"), pay(db, 50, "700000000002")
    assert status(db, await send_screenshot(db, auto, notifier, amount_egp=50, **HIDDEN)) == S.CONFIRMED


@pytest.mark.parametrize("second", [dict(sender=OTHER), dict(sender="MONA D****", egp=30), dict(at=later(minutes=30), egp=30), dict(at=later(minutes=-30), egp=30)])
async def test_someone_elses_or_much_later_money_is_not_added(db, auto, notifier, second):
    pay(db, 40, "700000000000")
    order = await send_screenshot(db, auto, notifier, amount_egp=40, ref="700000000000")
    pay(db, **{"egp": 60, "ref": "700000000009", **second})
    await settle(db, auto, notifier)
    assert status(db, order) == S.AWAITING_PROOF


async def test_the_exact_rest_from_the_same_person_counts_all_day(db, auto, notifier):
    pay(db, 40, "700000000000")
    order = await send_screenshot(db, auto, notifier, amount_egp=40, ref="700000000000")
    pay(db, 60, "700000000009", at=later(hours=5))
    await settle(db, auto, notifier)
    assert status(db, order) == S.CONFIRMED


async def test_the_same_person_with_two_half_paid_orders_is_not_guessed(db, auto, notifier):
    orders = []
    for n in (1, 2):
        pay(db, 40, f"70000000000{n}")
        orders.append(await send_screenshot(db, auto, notifier, user=n, amount_egp=40, ref=f"70000000000{n}"))
    pay(db, 60, "700000000009")
    await settle(db, auto, notifier)
    assert [status(db, o) for o in orders] == [S.AWAITING_PROOF] * 2


async def test_banks_that_hide_the_name_only_the_exact_rest_and_no_other_customer(db, auto, notifier):
    pay(db, 40, "700000000000", sender="")
    order = await send_screenshot(db, auto, notifier, amount_egp=40, ref="700000000000")
    rival = new_bound_order(db, auto, user_id=5, chat_id=5)["id"]
    pay(db, 60, "700000000009", sender="")
    await settle(db, auto, notifier)
    assert status(db, order) == S.AWAITING_PROOF
    await O.staff_cancel_order(db, notifier, rival, reason="", confirmed=True, staff="s")
    await settle(db, auto, notifier)
    assert status(db, order) == S.CONFIRMED


async def test_photo_of_a_part_that_was_already_added(db, auto, notifier, sender):
    pay(db, 40, "700000000000")
    order = await send_screenshot(db, auto, notifier, amount_egp=40, ref="700000000000")
    pay(db, 30, "700000000001")
    await settle(db, auto, notifier)
    await photo(db, auto, notifier, order, amount_egp=30, ref="700000000001")
    assert status(db, order) == S.AWAITING_PROOF and "30" in said(sender, "فاضل")[-1]
    assert not said(sender, "مش مظبوطة") and not said(sender, "فريقنا")


async def test_short_photos_are_not_a_customer_mistake(db, auto, notifier, sender):
    order = await send_screenshot(db, auto, notifier, amount_egp=40, **HIDDEN)
    await photo(db, auto, notifier, order, amount_egp=30, **HIDDEN)
    assert status(db, order) == S.AWAITING_PROOF
    assert db.one("SELECT failed_attempts FROM orders WHERE id = ?", (order,))["failed_attempts"] == 0
    assert said(sender, "هنجمع") and not said(sender, "مش مظبوطة")


# --- less work for staff ---

async def test_two_equal_names_without_a_photo_are_too_common_to_confirm(db, auto, notifier):
    order = new_bound_order(db, auto)["id"]
    with db.transaction() as conn:
        conn.execute("UPDATE orders SET customer_name = 'منى سعيد' WHERE id = ?", (order,))
    pay(db, 100, "700000000002")
    await settle(db, auto, notifier)
    assert status(db, order) == S.AWAITING_PROOF


async def test_money_with_the_customers_own_name_needs_no_photo(db, auto, notifier):
    order = new_bound_order(db, auto)["id"]
    with db.transaction() as conn:
        conn.execute("UPDATE orders SET customer_name = 'منى سعيد حسن' WHERE id = ?", (order,))
    new_bound_order(db, auto, user_id=5, chat_id=5)
    pay(db, 100, "700000000001", sender=OTHER)
    await settle(db, auto, notifier)
    assert status(db, order) == S.AWAITING_PROOF
    pay(db, 100, "700000000002")
    await settle(db, auto, notifier)
    assert status(db, order) == S.CONFIRMED


async def test_the_name_decides_between_two_customers(db, auto, notifier):
    new_bound_order(db, auto, user_id=5, chat_id=5)
    order = new_bound_order(db, auto)["id"]
    with db.transaction() as conn:
        conn.execute("UPDATE orders SET customer_name = 'منى سعيد' WHERE id = ?", (order,))
    pay(db, 100, "700000000002")
    await photo(db, auto, notifier, order, **HIDDEN)
    assert status(db, order) == S.CONFIRMED


async def test_the_same_customers_second_order_is_not_a_rival(db, auto, notifier):
    new_bound_order(db, auto)
    order = new_bound_order(db, auto)["id"]
    pay(db, 100, "700000000002", sender=OTHER)
    await photo(db, auto, notifier, order, **HIDDEN)
    assert status(db, order) == S.CONFIRMED


async def test_a_photo_is_accepted_during_review_and_stays_in_review(db, auto, notifier):
    order = await send_screenshot(db, auto, notifier)
    assert status(db, order) == S.NEEDS_REVIEW
    await photo(db, auto, notifier, order, ref="700000000005", recipient="someone.else@instapay")
    assert status(db, order) == S.NEEDS_REVIEW
    pay(db, 100, "700000000005")
    await settle(db, auto, notifier)
    assert status(db, order) == S.CONFIRMED


async def test_photos_per_order_are_limited(db, auto, notifier):
    order = await send_screenshot(db, auto, notifier)
    for _ in range(12):
        await photo(db, auto, notifier, order)
    assert db.one("SELECT COUNT(*) AS n FROM payment_proofs")["n"] <= 8


async def test_staff_who_do_not_answer_are_reminded_and_the_customer_is_told(db, auto, notifier, sender):
    automation_since(db)
    auto.staff_chat_id = STAFF
    order = await send_screenshot(db, auto, notifier)
    for minutes in (11, 12, 75, 76, 200):
        await run_staff_alerts(db, auto, notifier, later(minutes=minutes))
    assert len(said(sender, "محتاج منك إجراء", STAFF)) == 2
    assert len(said(sender, "لسه بنراجع")) == 1
    assert status(db, order) == S.NEEDS_REVIEW  # silence never confirms an order without money


async def test_digest_lists_what_waits_once(db, auto, notifier, sender):
    auto.staff_chat_id = STAFF
    order = await send_screenshot(db, auto, notifier)
    number = O.get_order(db, order)["order_number"]
    for _ in range(2):
        await run_digest(db, auto, notifier)
    assert len(said(sender, "ملخص", STAFF)) == 1 and len(said(sender, number, STAFF)) >= 1


async def test_nothing_waiting_and_nothing_sold_sends_no_digest(db, auto, notifier, sender):
    auto.staff_chat_id = STAFF
    await run_digest(db, auto, notifier)
    assert not sender.sent


async def test_silent_bank_messages_raise_one_alarm(db, auto, notifier, sender):
    automation_since(db)
    auto.staff_chat_id = STAFF
    for user in (1, 2, 3):
        await send_screenshot(db, auto, notifier, user=user, ref=f"70000000000{user}")
    for minutes in (11, 12):
        await run_staff_alerts(db, auto, notifier, later(minutes=minutes))
    assert len(said(sender, "رسايل البنك", STAFF)) == 1


# --- one tap for staff ---

async def test_staff_place_money_with_one_tap(db, auto, notifier):
    order = new_bound_order(db, auto)["id"]
    pay(db, 40, "700000000001", sender=OTHER), pay(db, 60, "700000000002", sender="")
    assert await staff_accept_transfer(db, auto, notifier, order, 1, staff="s") == "part"
    assert await staff_accept_transfer(db, auto, notifier, order, 1, staff="s") == "taken"
    assert await staff_accept_transfer(db, auto, notifier, order, 2, staff="s") == "confirmed"


async def expired_order(db, settings, notifier):
    automation_since(db)
    order = new_bound_order(db, settings)["id"]
    await run_expiry(db, settings, notifier, later(hours=25))
    assert status(db, order) == S.CANCELLED
    return order


async def test_a_photo_after_expiry_reopens_the_order(db, auto, notifier):
    order = await expired_order(db, auto, notifier)
    pay(db, 100, "700000000001")
    await photo(db, auto, notifier, order, ref="700000000001")
    assert status(db, order) == S.CONFIRMED


async def test_staff_can_place_late_money_on_an_expired_order_but_not_on_a_cancelled_one(db, auto, notifier):
    order = await expired_order(db, auto, notifier)
    pay(db, 100, "700000000001")
    assert await staff_accept_transfer(db, auto, notifier, order, 1, staff="s") == "confirmed"
    second = new_bound_order(db, auto, user_id=2, chat_id=2)["id"]
    await O.staff_cancel_order(db, notifier, second, reason="", confirmed=True, staff="s")
    pay(db, 100, "700000000002")
    assert await staff_accept_transfer(db, auto, notifier, second, 2, staff="s") == "closed"
    await photo(db, auto, notifier, second, user=2, ref="700000000002")
    assert status(db, second) == S.CANCELLED


async def test_a_part_paid_order_never_expires(db, auto, notifier):
    automation_since(db)
    order = new_bound_order(db, auto)["id"]
    pay(db, 40, "700000000001")
    await staff_accept_transfer(db, auto, notifier, order, 1, staff="s")
    await run_expiry(db, auto, notifier, later(hours=25))
    assert status(db, order) == S.AWAITING_PROOF


async def test_extra_money_after_confirmation_is_reported(db, auto, notifier, sender):
    automation_since(db)
    auto.staff_chat_id = STAFF
    pay(db, 100, "700000000001")
    order = await send_screenshot(db, auto, notifier, ref="700000000001")
    pay(db, 70, "700000000002")
    await run_staff_alerts(db, auto, notifier, later(minutes=11))
    assert said(sender, O.get_order(db, order)["order_number"], STAFF)
    assert await staff_accept_transfer(db, auto, notifier, order, 2, staff="s") == "extra"


# --- things that break ---

async def test_an_order_left_half_read_goes_to_staff(db, auto, notifier):
    order = await send_screenshot(db, auto, notifier)
    with db.transaction() as conn:
        conn.execute("UPDATE orders SET status = 'PROCESSING_PROOF' WHERE id = ?", (order,))
    recover_stuck(db, utcnow())
    assert status(db, order) == S.PROCESSING_PROOF  # still being read
    recover_stuck(db, later(minutes=10))
    assert status(db, order) == S.NEEDS_REVIEW


async def test_a_confirmation_lost_in_a_crash_is_sent_later(db, auto, notifier, sender):
    pay(db, 100, "700000000001")
    order = await send_screenshot(db, auto, notifier, ref="700000000001")
    with db.transaction() as conn:
        conn.execute("DELETE FROM notifications WHERE kind = 'order_confirmed'")
    await settle(db, auto, notifier)
    await settle(db, auto, notifier)
    assert status(db, order) == S.CONFIRMED and len(said(sender, "تم تأكيد طلبك")) == 2


async def test_names_of_unrelated_payers_are_forgotten(db, auto, notifier):
    pay(db, 7000, "700000000001")
    with db.transaction() as conn:
        conn.execute("UPDATE received_transfers SET created_at = ?", ((utcnow() - timedelta(days=3)).isoformat(timespec="seconds"),))
    await settle(db, auto, notifier)
    assert db.one("SELECT sender_name FROM received_transfers")["sender_name"] == ""


def test_double_press_on_the_order_button_makes_one_order(db, settings):
    args = (db, settings, "عميل تجريبي", "01012345678", "عنوان تجريبي للاختبار، القاهرة")
    first = O.checkout_order(*args, {"SM-OUD-100": 1})
    assert O.checkout_order(*args, {"SM-OUD-100": 1})["id"] == first["id"]
    assert O.checkout_order(*args, {"SM-OUD-100": 2})["id"] != first["id"]


# --- the buttons themselves ---

class Chat:
    def __init__(self, id):
        self.id, self.said, self.buttons = id, [], []

    async def send_message(self, text, reply_markup=None):
        self.said.append(text)
        self.buttons += [b.callback_data for row in (reply_markup.inline_keyboard if reply_markup else []) for b in row]

    async def send_photo(self, data, caption=None):
        self.said.append(f"photo {caption}")


async def test_staff_settle_from_telegram_and_nobody_else_can(db, auto, notifier):
    from app.staff_chat import on_staff_button
    auto.staff_chat_id = STAFF
    order = await send_screenshot(db, auto, notifier)
    stranger, staff = Chat(111), Chat(STAFF)
    await on_staff_button(db, auto, notifier, stranger, f"staff:yes:{order}")
    assert status(db, order) == S.NEEDS_REVIEW and not stranger.said
    await on_staff_button(db, auto, notifier, staff, f"staff:pic:{order}")
    await on_staff_button(db, auto, notifier, staff, f"staff:ask:{order}")
    assert staff.said[0].startswith("photo") and status(db, order) == S.NEEDS_REVIEW
    await on_staff_button(db, auto, notifier, staff, staff.buttons[-1])
    assert status(db, order) == S.CONFIRMED
    await on_staff_button(db, auto, notifier, staff, staff.buttons[-1])  # pressed twice
    assert "مينفعش" in staff.said[-1]
    for junk in ("staff:", "staff:yes", "staff:yes:x", "staff:yes:999", "staff:money:1"):
        await on_staff_button(db, auto, notifier, staff, junk)


# --- every open order asks for its own amount ---

@pytest.fixture
def own_amounts(auto):
    auto.unique_deposit = True
    return auto


def dues(db):
    return [o["deposit_piastres"] // 100 for o in db.all("SELECT * FROM orders ORDER BY id")]


def test_open_orders_get_different_whole_pounds_and_free_ones_are_used_again(db, own_amounts):
    first = new_bound_order(db, own_amounts)["id"]
    for user in (2, 3):
        new_bound_order(db, own_amounts, user_id=user, chat_id=user)
    assert dues(db) == [101, 102, 103]  # never the usual 100, which people also pay outside the bot
    with db.transaction() as conn:
        conn.execute("UPDATE orders SET status = 'CONFIRMED' WHERE id = ?", (first,))
    new_bound_order(db, own_amounts, user_id=4, chat_id=4)
    assert dues(db)[-1] == 101


def test_the_extra_is_small_and_never_more_than_the_order(db, own_amounts):
    for user in range(1, 14):
        new_bound_order(db, own_amounts, user_id=user, chat_id=user)
    assert max(dues(db)) == 110 and dues(db)[-1] == 100


async def test_an_amount_that_only_one_order_asked_for_needs_no_photo(db, own_amounts, notifier):
    first = new_bound_order(db, own_amounts, user_id=5, chat_id=5)["id"]
    second = new_bound_order(db, own_amounts)["id"]
    pay(db, 100, "700000000001", sender=OTHER)  # the usual amount says nothing
    pay(db, 102, "700000000002", sender=OTHER)
    await settle(db, own_amounts, notifier)
    assert status(db, first) == S.AWAITING_PROOF and status(db, second) == S.CONFIRMED


async def test_with_own_amounts_another_waiting_customer_does_not_block(db, own_amounts, notifier):
    order = new_bound_order(db, own_amounts)["id"]
    new_bound_order(db, own_amounts, user_id=5, chat_id=5)
    pay(db, 101, "700000000002", sender="")
    await photo(db, own_amounts, notifier, order, amount_egp=101, **HIDDEN)
    assert status(db, order) == S.CONFIRMED


async def test_a_false_picture_does_not_win_a_strangers_usual_amount(db, own_amounts, notifier):
    order = new_bound_order(db, own_amounts)["id"]
    pay(db, 100, "700000000002", sender=OTHER)
    await photo(db, own_amounts, notifier, order, amount_egp=100, **HIDDEN)
    await photo(db, own_amounts, notifier, order, amount_egp=101, **HIDDEN)
    assert status(db, order) != S.CONFIRMED


async def test_own_amount_is_not_used_when_the_picture_shows_another_reference(db, own_amounts, notifier):
    new_bound_order(db, own_amounts, user_id=5, chat_id=5)
    order = new_bound_order(db, own_amounts)["id"]
    await photo(db, own_amounts, notifier, order, amount_egp=102, ref="700000000009")
    pay(db, 102, "700000000002", sender=OTHER)
    await settle(db, own_amounts, notifier)
    assert status(db, order) == S.NEEDS_REVIEW


# --- the same with piastres: 100.37 instead of 101, so many more orders fit and nobody sees a higher price ---

@pytest.fixture
def piastres(own_amounts):
    own_amounts.unique_deposit = "piastres"
    return own_amounts


def test_the_setting(tmp_path, monkeypatch):
    for value, expected in (("true", True), ("Piastres", "piastres"), ("false", False), ("", False)):
        monkeypatch.setenv("UNIQUE_DEPOSIT", value)
        assert load_settings().unique_deposit == expected


def test_piastres_that_people_do_not_round_or_mistype(db, piastres):
    for user in range(1, 86):
        new_bound_order(db, piastres, user_id=user, chat_id=user)
    amounts = [o["deposit_piastres"] for o in db.all("SELECT * FROM orders ORDER BY id")]
    assert amounts[:9] == [100_11, 100_12, 100_13, 100_14, 100_15, 100_16, 100_17, 100_18, 100_19] and len(set(amounts)) == 85
    assert all(a % 10 and a % 100 > 10 for a in amounts)  # 100.40 is typed as 100.4, and 100.04 too
    assert max(amounts[:81]) == 100_99 and max(amounts) == 101_14


def test_never_more_than_the_whole_order(db, piastres):
    piastres.shop = replace(piastres.shop, deposit_piastres=10_000_00)
    order = new_bound_order(db, piastres)
    assert order["deposit_piastres"] == order["total_piastres"]


async def test_piastres_need_no_photo_and_the_courier_collects_whole_pounds(db, piastres, notifier, sender):
    first = new_bound_order(db, piastres, user_id=5, chat_id=5)["id"]
    second = new_bound_order(db, piastres)["id"]
    pay(db, 100.12, "700000000002", sender=OTHER)
    await settle(db, piastres, notifier)
    order = O.get_order(db, second)
    assert (status(db, first), order["status"]) == (S.AWAITING_PROOF, S.CONFIRMED)
    assert O.left_to_collect(db, order) == order["total_piastres"] - 101_00  # 88 piastres in the customer's favour
    assert said(sender, format_egp(order["total_piastres"] - 101_00))


def test_the_customer_is_told_to_write_the_piastres(db, piastres):
    order = new_bound_order(db, piastres)
    text = M.order_summary(order, O.get_items(db, order["id"]), piastres)
    assert "<code>100.11</code>" in text and "القروش" in text and format_egp(order["total_piastres"] - 101_00) in text


async def test_the_usual_deposit_is_enough_when_it_is_surely_theirs(db, own_amounts, notifier, sender):
    new_bound_order(db, own_amounts, user_id=5, chat_id=5)
    order = new_bound_order(db, own_amounts)["id"]  # asked for 102
    pay(db, 100, "700000000002", sender=OTHER)
    await photo(db, own_amounts, notifier, order, amount_egp=100, ref="700000000002")
    assert status(db, order) == S.CONFIRMED and not said(sender, "فاضل")


async def test_the_usual_deposit_with_a_hidden_reference_needs_the_name_or_staff(db, own_amounts, notifier, sender):
    automation_since(db)
    own_amounts.staff_chat_id = STAFF
    order = new_bound_order(db, own_amounts)["id"]
    pay(db, 100, "700000000002", sender=OTHER)
    await photo(db, own_amounts, notifier, order, amount_egp=100, **HIDDEN)
    assert status(db, order) != S.CONFIRMED and not said(sender, "وصلنا لحد دلوقتي")
    await run_staff_alerts(db, own_amounts, notifier, later(minutes=11))
    assert said(sender, "تبع أنهي طلب", STAFF)
    assert await staff_accept_transfer(db, own_amounts, notifier, order, 1, staff="s") == "confirmed"

    named = new_bound_order(db, own_amounts, user_id=6, chat_id=6)["id"]
    with db.transaction() as conn:
        conn.execute("UPDATE orders SET customer_name = 'منى سعيد' WHERE id = ?", (named,))
    pay(db, 100, "700000000003")
    await photo(db, own_amounts, notifier, named, user=6, amount_egp=100, **HIDDEN)
    assert status(db, named) == S.CONFIRMED


async def test_the_usual_deposit_without_a_photo_is_still_shown_to_staff(db, own_amounts, notifier, sender):
    automation_since(db)
    own_amounts.staff_chat_id = STAFF
    order = new_bound_order(db, own_amounts)["id"]
    pay(db, 100, "700000000002", sender="")
    await run_staff_alerts(db, own_amounts, notifier, later(minutes=11))
    assert said(sender, O.get_order(db, order)["order_number"], STAFF)


async def test_the_most_likely_order_is_among_the_buttons(db, auto, notifier, sender):
    automation_since(db)
    auto.staff_chat_id = STAFF
    order = new_bound_order(db, auto)["id"]
    with db.transaction() as conn:
        conn.execute("UPDATE orders SET customer_name = 'منى سعيد' WHERE id = ?", (order,))
    for user in range(2, 10):
        new_bound_order(db, auto, user_id=user, chat_id=user)
    pay(db, 100, "700000000002")
    await run_staff_alerts(db, auto, notifier, later(minutes=11))
    assert said(sender, O.get_order(db, order)["order_number"], STAFF)


async def test_digest_lists_counted_money_to_compare_with_the_bank(db, auto, notifier, sender):
    auto.staff_chat_id = STAFF
    pay(db, 100, "700000004321")
    order = await send_screenshot(db, auto, notifier, ref="700000004321")
    pay(db, 7000, "700000009999", sender=OTHER)  # private money is not listed
    await run_digest(db, auto, notifier)
    text = said(sender, "ملخص", STAFF)[0]
    assert "4321" in text and O.get_order(db, order)["order_number"] in text and "9999" not in text and "7,000" not in text


# --- bank messages that look like money but are not ---

@pytest.mark.parametrize("text", [
    "تم رد مبلغ 100 جم الى حسابكم إضافة رقم مرجعي 700000000001 يوم 22-12-2026 الساعة 18:09",
    "تم إضافة مبلغ 100 جم عكس عملية رقم مرجعي 700000000001 يوم 22-12-2026 الساعة 18:09",
    "تم إضافة استرداد بمبلغ 100 جم رقم مرجعي 700000000001 يوم 22-12-2026 الساعة 18:09",
    "لم يتم إضافة تحويل لحظي بمبلغ 100 جم رقم مرجعي 700000000001 يوم 22-12-2026 الساعة 18:09",
    "EGP 100 credited as reversal ref 700000000001 on 22/12/2026 18:09",
])
def test_returned_money_is_not_a_payment(text):
    from app.settlement import SmsNotUnderstood
    with pytest.raises(SmsNotUnderstood):
        parse_bank_sms(text)


def test_a_name_with_similar_letters_is_still_a_payment():
    sms = "تم إضافة تحويل لحظي لبطاقتكم xxxx1234 بمبلغ 4.00 جم من وردة ردينة عكاشة رقم مرجعي 613301756820 يوم 22-12-2026 الساعة 18:09"
    assert parse_bank_sms(sms)["sender_name"] == "وردة ردينة عكاشة"


async def test_too_many_photos_hand_the_order_to_staff(db, auto, notifier):
    order = new_bound_order(db, auto)["id"]
    for _ in range(9):
        await photo(db, auto, notifier, order, amount_egp=40, **HIDDEN)
    row = O.get_order(db, order)
    assert row["status"] == S.NEEDS_REVIEW and row["needs_staff_contact"] == 1


async def test_staff_tap_while_the_picture_is_being_read(db, auto, notifier):
    order = await send_screenshot(db, auto, notifier)
    pay(db, 40, "700000000008", sender=OTHER)
    with db.transaction() as conn:
        conn.execute("UPDATE orders SET status = 'PROCESSING_PROOF' WHERE id = ?", (order,))
    assert await staff_accept_transfer(db, auto, notifier, order, 1, staff="s") == "busy"
    assert db.one("SELECT order_id FROM received_transfers")["order_id"] is None


async def test_a_failed_staff_message_is_sent_again_with_its_buttons_only(db, auto, notifier, sender):
    automation_since(db)
    auto.staff_chat_id = STAFF
    new_bound_order(db, auto)
    pay(db, 100, "700000000001", sender="")
    sender.fail = True
    await run_staff_alerts(db, auto, notifier, later(minutes=11))
    sender.fail = False
    await notifier.resend_failed()
    assert not said(sender, "تبع أنهي طلب", STAFF)  # this path has no buttons
    await run_staff_alerts(db, auto, notifier, later(minutes=12))
    assert len(said(sender, "تبع أنهي طلب", STAFF)) == 1


async def test_order_page_shows_what_arrived(db, auto, notifier):
    from fastapi.testclient import TestClient

    from app.main import create_app
    order = new_bound_order(db, auto)["id"]
    pay(db, 40, "700000000001")
    await staff_accept_transfer(db, auto, notifier, order, 1, staff="s")
    with TestClient(create_app(auto, start_telegram=False)) as client:
        page = client.get(f"/order/{O.get_order(db, order)['view_token']}").text
        assert "وصل من العربون" in page and "40 ج.م" in page and "60 ج.م" in page
        pay(db, 70, "700000000002")
        await settle(db, auto, notifier)
        page = client.get(f"/order/{O.get_order(db, order)['view_token']}").text
        assert "وصل من العربون" not in page and "2,340 ج.م" in page  # 110 was paid, so less is left for the courier


async def test_the_rest_to_collect_counts_only_money_that_came(db, own_amounts, notifier, sender):
    new_bound_order(db, own_amounts, user_id=5, chat_id=5)
    order = new_bound_order(db, own_amounts)["id"]  # asked for 102, sent 100
    pay(db, 100, "700000000002")
    await photo(db, own_amounts, notifier, order, amount_egp=100, ref="700000000002")
    assert "2,350 ج.م" in said(sender, "تم تأكيد طلبك")[0]
    assert O.get_order(db, order)["deposit_piastres"] == 100_00


async def test_a_part_could_be_from_any_waiting_customer(db, own_amounts, notifier):
    order = new_bound_order(db, own_amounts)["id"]
    new_bound_order(db, own_amounts, user_id=5, chat_id=5)
    pay(db, 30, "700000000002", sender=OTHER)
    await photo(db, own_amounts, notifier, order, amount_egp=30, **HIDDEN)
    assert db.one("SELECT order_id FROM received_transfers")["order_id"] is None


@pytest.mark.parametrize("hour, digests", [(12, 1), (20, 1), (15, 0)])
async def test_the_summary_still_comes_when_n8n_is_off(db, auto, notifier, sender, hour, digests):
    from app.automation import CAIRO, run_everything
    automation_since(db)
    auto.staff_chat_id = STAFF
    await send_screenshot(db, auto, notifier)
    now = utcnow().astimezone(CAIRO).replace(hour=hour, minute=1)
    for _ in range(2):
        await run_everything(db, auto, notifier, now)
    assert len(said(sender, "ملخص", STAFF)) == digests
    assert len(said(sender, "n8n واقف", STAFF)) == 1


async def part_paid_rival(db, auto, notifier, sender_name=""):
    """Paid 30 of 100. Staff placed it, because the amount in the picture could not be read."""
    rival = new_bound_order(db, auto, user_id=5, chat_id=5)["id"]
    pay(db, 30, "700000000009", sender=sender_name)
    await photo(db, auto, notifier, rival, user=5, **{**HIDDEN, "amount_egp": None})
    if db.one("SELECT order_id FROM received_transfers")["order_id"] is None:
        assert await staff_accept_transfer(db, auto, notifier, rival, 1, staff="s") == "part"
    return rival


async def test_a_picture_already_counted_does_not_block_others(db, auto, notifier):
    await part_paid_rival(db, auto, notifier)
    order = new_bound_order(db, auto)["id"]
    pay(db, 80, "700000000001", sender="")
    await photo(db, auto, notifier, order, amount_egp=80, **HIDDEN)
    assert db.one("SELECT order_id FROM received_transfers WHERE id = 2")["order_id"] == order


async def test_the_rest_a_rival_owes_is_not_taken_by_another(db, auto, notifier):
    await part_paid_rival(db, auto, notifier)
    order = new_bound_order(db, auto)["id"]
    pay(db, 70, "700000000001", sender="")
    await photo(db, auto, notifier, order, amount_egp=70, **HIDDEN)
    assert db.one("SELECT order_id FROM received_transfers WHERE id = 2")["order_id"] is None


async def test_the_reminder_after_a_part_says_what_came(db, auto, notifier, sender):
    from app.automation import run_reminders
    automation_since(db)
    order = new_bound_order(db, auto)["id"]
    pay(db, 30, "700000000001")
    await staff_accept_transfer(db, auto, notifier, order, 1, staff="s")
    sender.sent.clear()
    await run_reminders(db, auto, notifier, later(minutes=auto.reminder_minutes + 1))
    [text] = [t for c, t in sender.sent if c == 111]
    assert "وصلنا" in text and "30 ج.م" in text and "70 ج.م" in text
    assert "لسه مستنيين صورة تحويل العربون" not in text


async def test_the_reminder_opens_instapay(db, auto, notifier, monkeypatch):
    from dataclasses import replace

    from app.automation import run_reminders
    automation_since(db)
    auto.shop = replace(auto.shop, pay_link="https://ipn.eg/C/Q/someone/instapay")
    new_bound_order(db, auto)
    seen = []
    send = notifier.sender.send

    async def watch(chat_id, text, reply_markup=None):
        seen.append(reply_markup)
        return await send(chat_id, text, reply_markup)
    monkeypatch.setattr(notifier.sender, "send", watch)
    await run_reminders(db, auto, notifier, later(minutes=auto.reminder_minutes + 1))
    assert seen[0].inline_keyboard[0][0].url == auto.shop.pay_link


async def test_staff_see_what_is_still_missing_not_the_whole_deposit(db, auto, notifier, sender):
    from app.staff_chat import on_staff_button
    automation_since(db)
    auto.staff_chat_id = STAFF
    order = new_bound_order(db, auto)["id"]
    pay(db, 30, "700000000001")
    await staff_accept_transfer(db, auto, notifier, order, 1, staff="s")
    await photo(db, auto, notifier, order, **{**HIDDEN, "amount_egp": None})
    assert status(db, order) == S.NEEDS_REVIEW
    sender.sent.clear()
    await run_staff_alerts(db, auto, notifier, later(minutes=11))
    card = said(sender, "محتاج منك إجراء", STAFF)[0]
    assert "30 ج.م" in card and "70 ج.م" in card
    staff = Chat(STAFF)
    await on_staff_button(db, auto, notifier, staff, f"staff:ask:{order}")
    assert "70 ج.م" in staff.said[-1] and "100 ج.م" not in staff.said[-1]


async def test_a_late_press_answers_in_arabic(db, auto, notifier):
    from app.staff_chat import on_staff_button
    auto.staff_chat_id = STAFF
    order, staff = new_bound_order(db, auto)["id"], Chat(STAFF)
    await on_staff_button(db, auto, notifier, staff, f"staff:yes:{order}")
    assert "AWAITING" not in staff.said[-1] and "في انتظار صورة التحويل" in staff.said[-1]


async def test_extra_money_is_taken_off_the_rest_when_staff_confirm_too(db, auto, notifier, sender):
    order = new_bound_order(db, auto)["id"]
    await photo(db, auto, notifier, order, amount_egp=150, ref="700000000007", transfer_status="success")  # one digit misread
    pay(db, 150, "700000000001")
    assert status(db, order) == S.NEEDS_REVIEW
    await O.staff_confirm_payment(db, notifier, order, verified_receipt=True, staff="s")
    assert db.one("SELECT order_id FROM received_transfers")["order_id"] == order
    assert "2,300 ج.م" in said(sender, "تم تأكيد طلبك")[0]


async def test_the_chat_knows_what_was_paid(db, auto, notifier):
    from app.assistant import CustomerTools
    order = new_bound_order(db, auto)
    tools = CustomerTools(db, auto, notifier, 111, 111)
    assert "deposit_received" not in tools.brief()[0]
    pay(db, 30, "700000000001")
    await staff_accept_transfer(db, auto, notifier, order["id"], 1, staff="s")
    facts = tools.brief()[0]
    assert (facts["deposit_received"], facts["deposit_still_missing"]) == ("30 ج.م", "70 ج.م")
    pay(db, 120, "700000000002")
    await staff_accept_transfer(db, auto, notifier, order["id"], 2, staff="s")
    assert tools.order_details(order["order_number"])["remaining_on_delivery"] == "2,300 ج.م"


async def test_the_dashboard_shows_what_the_courier_takes(db, auto, notifier):
    from fastapi.testclient import TestClient

    from app.main import create_app

    from .test_staff_and_web import _login
    order = new_bound_order(db, auto)["id"]
    pay(db, 150, "700000000001")
    await staff_accept_transfer(db, auto, notifier, order, 1, staff="s")
    with TestClient(create_app(auto, start_telegram=False)) as client:
        _login(client)
        assert "2,300 ج.م" in client.get(f"/admin/orders/{order}").text


async def test_no_reply_asks_for_the_whole_deposit_again(db, auto, notifier, tmp_path):
    from dataclasses import replace
    from types import SimpleNamespace

    from app import messages_ar as M
    from app.assistant import CustomerTools
    from app.conversation import _send_qr
    from app.rule_chat import next_step, payment_text
    order = new_bound_order(db, auto)
    tools = CustomerTools(db, auto, notifier, 111, 111)
    assert "100 ج.م" in payment_text(tools, order) and "100 ج.م" in next_step(tools, order)
    pay(db, 30, "700000000001")
    await staff_accept_transfer(db, auto, notifier, order["id"], 1, staff="s")
    order = O.get_order(db, order["id"])
    qr = tmp_path / "qr.png"
    qr.write_bytes(make_png())
    captions = []

    class QrChat:
        async def send_photo(self, data, caption=None, parse_mode=None):
            captions.append(caption)
    await _send_qr(SimpleNamespace(db=db, settings=replace(auto, shop=replace(auto.shop, pay_qr=qr))), QrChat(), order)
    summary = M.order_summary(order, O.get_items(db, order["id"]), auto, O.money_received(db, order["id"]))
    for text in (payment_text(tools, order), next_step(tools, order), captions[0], summary):
        assert "70 ج.م" in text, text
    for text in (payment_text(tools, order), next_step(tools, order), captions[0]):
        assert "100 ج.م" not in text, text


def test_a_shop_that_confirms_by_amount_asks_for_different_amounts_unless_told_not_to(monkeypatch):
    """Without it, 6 of 240 rehearsed days ended with an unpaid order confirmed by a stranger's transfer of the same amount."""
    monkeypatch.setenv("AUTO_CONFIRM", "true")
    monkeypatch.setenv("MATCH_WITHOUT_REFERENCE", "true")
    for value, expected in (("", True), ("piastres", "piastres"), ("false", False)):
        monkeypatch.setenv("UNIQUE_DEPOSIT", value)
        assert load_settings().unique_deposit == expected


def test_the_shop_page_says_that_the_deposit_can_be_a_little_more(own_amounts):
    from fastapi.testclient import TestClient
    from app.main import create_app
    with TestClient(create_app(own_amounts, start_telegram=False)) as page:
        assert "بيتخصموا من الباقي" in page.get("/").text
    own_amounts.unique_deposit = False
    with TestClient(create_app(own_amounts, start_telegram=False)) as page:
        assert "بيتخصموا من الباقي" not in page.get("/").text
