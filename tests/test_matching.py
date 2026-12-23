"""The money reached the bank, but the screenshot does not say the same thing, or does not say enough."""
from datetime import timedelta

import pytest

from app import messages_ar as M
from app import orders as O
from app.automation import automation_since, run_staff_alerts
from app.db import utcnow
from app.proofs import add_typed_reference, handle_proof_upload
from app.settlement import settle
from app.states import OrderStatus as S

from .conftest import make_png, new_bound_order
from .test_automation import later
from .test_proofs import matching
from .test_settlement import REF, RealReader, money, send_screenshot, status


@pytest.fixture
def auto(settings):
    settings.auto_confirm = settings.match_without_reference = True
    return settings


HIDDEN = dict(ref=None, transfer_datetime=None, transfer_status="success")  # what 19 of 20 real InstaPay screenshots look like


# --- the bank names the same transfer, so its word beats the picture ---

@pytest.mark.parametrize("wrong", [{"amount_egp": 10}, {"recipient": "someone.else@instapay"}, {"recipient": None},
                                   {"transfer_status": "pending"}, {"transfer_datetime": None}])
@pytest.mark.parametrize("money_first", [True, False])
async def test_same_reference_confirms_even_if_the_picture_was_misread(db, auto, notifier, sender, wrong, money_first):
    if money_first:
        money(db)
    order = await send_screenshot(db, auto, notifier, **wrong)
    if not money_first:
        assert status(db, order) != S.CONFIRMED
        money(db)
        await settle(db, auto, notifier)
    assert status(db, order) == S.CONFIRMED
    if money_first:  # no "something is wrong" just before "confirmed"
        assert not any("مش مظبوطة" in t for _, t in sender.sent)


async def test_same_reference_but_the_bank_received_too_little(db, auto, notifier):
    money(db, amount=50_00)
    assert status(db, await send_screenshot(db, auto, notifier)) != S.CONFIRMED


async def test_staff_refusal_is_not_overruled_by_a_later_message(db, auto, notifier):
    order = await send_screenshot(db, auto, notifier)
    await O.staff_reject_proof(db, notifier, order, reason="not ours", staff="s")
    money(db)
    await settle(db, auto, notifier)
    assert status(db, order) == S.AWAITING_PROOF


# --- the picture hides the reference: amount + time, only when nobody else could own the money ---

@pytest.mark.parametrize("money_first", [True, False])
async def test_hidden_reference_confirms_when_only_one_order_fits(db, auto, notifier, sender, money_first):
    if money_first:
        money(db)
    order = await send_screenshot(db, auto, notifier, **HIDDEN)
    if not money_first:
        assert status(db, order) == S.AWAITING_PROOF
        money(db)
        await settle(db, auto, notifier)
    assert status(db, order) == S.CONFIRMED
    assert any("متحوّلش تاني" in t for _, t in sender.sent) is not money_first


async def test_hidden_reference_is_off_unless_the_shop_turns_it_on(db, auto, notifier):
    auto.match_without_reference = False
    money(db)
    assert status(db, await send_screenshot(db, auto, notifier, **HIDDEN)) == S.AWAITING_PROOF


async def test_hidden_reference_waits_when_another_customer_could_have_paid(db, auto, notifier):
    new_bound_order(db, auto, user_id=5, chat_id=5)  # was told where to pay, and has sent nothing yet
    money(db)
    assert status(db, await send_screenshot(db, auto, notifier, **HIDDEN)) == S.AWAITING_PROOF


async def test_hidden_reference_waits_when_two_transfers_fit(db, auto, notifier):
    money(db)
    money(db, ref="700000000002")
    assert status(db, await send_screenshot(db, auto, notifier, **HIDDEN)) == S.AWAITING_PROOF


@pytest.mark.parametrize("transfer", [{"amount": 101_00}, {"at": later(minutes=-60)}, {"amount": 50_00}])
async def test_hidden_reference_needs_the_same_amount_and_time(db, auto, notifier, transfer):
    money(db, **transfer)
    assert status(db, await send_screenshot(db, auto, notifier, **HIDDEN)) == S.AWAITING_PROOF


@pytest.mark.parametrize("wrong", [{"recipient": "someone.else@instapay"}, {"transfer_status": "failed"}, {"amount_egp": 50}])
async def test_hidden_reference_never_excuses_a_clear_mismatch(db, auto, notifier, wrong):
    money(db)
    assert status(db, await send_screenshot(db, auto, notifier, **{**HIDDEN, **wrong})) == S.AWAITING_PROOF


async def test_a_visible_reference_that_the_bank_did_not_report_is_never_matched_by_amount(db, auto, notifier):
    money(db, ref="700000000003")
    assert status(db, await send_screenshot(db, auto, notifier)) == S.NEEDS_REVIEW


async def test_the_money_is_spent_once(db, auto, notifier):
    money(db)
    first = await send_screenshot(db, auto, notifier, user=1, **HIDDEN)
    second = await send_screenshot(db, auto, notifier, user=2, **HIDDEN)
    assert (status(db, first), status(db, second)) == (S.CONFIRMED, S.AWAITING_PROOF)


async def test_money_confirmed_by_staff_cannot_pay_for_another_order(db, auto, notifier):
    order = await send_screenshot(db, auto, notifier, ref="700000000004")  # misread
    money(db)
    await O.staff_confirm_payment(db, notifier, order, verified_receipt=True, staff="s")
    second = await send_screenshot(db, auto, notifier, user=2, **HIDDEN)
    assert (status(db, order), status(db, second)) == (S.CONFIRMED, S.AWAITING_PROOF)


# --- the customer types the number ---

@pytest.mark.parametrize("text", [REF, f"رقم العملية {REF}", "٦١٣٣٠١٧٥٦٨٢٠"])
async def test_typed_reference_confirms(db, auto, notifier, text):
    new_bound_order(db, auto, user_id=5, chat_id=5)  # so amount and time are not enough
    money(db)
    order = await send_screenshot(db, auto, notifier, **HIDDEN)
    reply = await add_typed_reference(db, auto, notifier, order, text)
    assert reply is not None and status(db, order) == S.CONFIRMED


async def test_a_typed_number_that_the_bank_reported_needs_no_picture(db, auto, notifier):
    new_bound_order(db, auto, user_id=5, chat_id=5)
    order = new_bound_order(db, auto)["id"]
    assert await add_typed_reference(db, auto, notifier, order, REF) == M.REFERENCE_NEEDS_PHOTO  # nothing from the bank yet
    money(db)
    assert await add_typed_reference(db, auto, notifier, order, REF) == "" and status(db, order) == S.CONFIRMED
    other = new_bound_order(db, auto, user_id=6, chat_id=6)["id"]
    assert await add_typed_reference(db, auto, notifier, other, REF) == M.REFERENCE_USED and status(db, other) == S.AWAITING_PROOF


async def test_a_typed_number_of_a_part_asks_for_the_rest(db, auto, notifier, sender):
    order = new_bound_order(db, auto)["id"]
    money(db, amount=60_00)
    assert await add_typed_reference(db, auto, notifier, order, REF) == ""
    assert status(db, order) == S.AWAITING_PROOF and "40 ج.م" in sender.sent[-1][1]
    assert "40 ج.م" in await add_typed_reference(db, auto, notifier, order, REF)  # typed again
    money(db, ref="700000000009", amount=40_00)
    assert await add_typed_reference(db, auto, notifier, order, "700000000009") == "" and status(db, order) == S.CONFIRMED
    assert sum("تم تأكيد طلبك" in t for _, t in sender.sent) == 1


@pytest.mark.parametrize("off", ["old money", "auto_confirm"])
async def test_a_typed_number_alone_is_not_always_enough(db, auto, notifier, off):
    order = new_bound_order(db, auto)["id"]
    money(db, at=later(days=-2) if off == "old money" else None)
    auto.auto_confirm = off != "auto_confirm"
    assert await add_typed_reference(db, auto, notifier, order, REF) == M.REFERENCE_NEEDS_PHOTO
    assert status(db, order) == S.AWAITING_PROOF


async def test_numbers_cannot_be_guessed(db, auto, notifier):
    order = new_bound_order(db, auto)["id"]
    money(db)
    for n in range(5):
        await add_typed_reference(db, auto, notifier, order, f"70000000000{n}")
    assert await add_typed_reference(db, auto, notifier, order, REF) == M.REFERENCE_NEEDS_PHOTO
    assert status(db, order) == S.AWAITING_PROOF


async def test_typed_text_that_is_not_a_reference_goes_to_the_chat(db, auto, notifier):
    order = await send_screenshot(db, auto, notifier, **HIDDEN)
    for text in ("01012345678", "بكام العطر؟", "123456"):
        assert await add_typed_reference(db, auto, notifier, order, text) is None


async def test_a_typed_number_cannot_be_someone_elses(db, auto, notifier):
    money(db)
    await send_screenshot(db, auto, notifier, user=1)
    bare = new_bound_order(db, auto, user_id=7, chat_id=7)["id"]
    thief = await send_screenshot(db, auto, notifier, user=2, **HIDDEN)
    for order in (bare, thief):
        assert await add_typed_reference(db, auto, notifier, order, REF) == M.REFERENCE_USED
        assert status(db, order) == S.AWAITING_PROOF


async def test_a_number_on_somebodys_picture_is_theirs_even_before_the_money_is_placed(db, auto, notifier):
    owner = await send_screenshot(db, auto, notifier, user=1)
    bare = new_bound_order(db, auto, user_id=7, chat_id=7)["id"]
    money(db)  # stored, not placed yet
    assert await add_typed_reference(db, auto, notifier, bare, REF) == M.REFERENCE_USED
    await settle(db, auto, notifier)
    assert (status(db, owner), status(db, bare)) == (S.CONFIRMED, S.AWAITING_PROOF)


# --- money nobody could place ---

async def test_staff_are_told_once_about_money_without_an_order_and_can_confirm(db, auto, notifier, sender):
    automation_since(db)
    auto.staff_chat_id = 999
    order = await send_screenshot(db, auto, notifier, amount_egp=60, **HIDDEN)  # misread
    money(db, amount=50_00)
    await settle(db, auto, notifier)
    assert not [t for c, t in sender.sent if c == 999]
    for _ in range(2):
        await run_staff_alerts(db, auto, notifier, later(minutes=11))
    told = [t for c, t in sender.sent if c == 999]
    assert len(told) == 1 and "50" in told[0] and O.get_order(db, order)["order_number"] in told[0]
    assert status(db, order) == S.NEEDS_REVIEW
    await O.staff_confirm_payment(db, notifier, order, verified_receipt=True, staff="s")
    assert db.one("SELECT order_id FROM received_transfers")["order_id"] == order


async def test_the_owners_private_transfers_are_not_reported(db, auto, notifier, sender):
    automation_since(db)
    auto.staff_chat_id = 999
    money(db, amount=7000_00)
    new_bound_order(db, auto)
    await run_staff_alerts(db, auto, notifier, later(minutes=11))
    assert not [t for c, t in sender.sent if c == 999]


# --- the deposit in two payments ---

@pytest.mark.parametrize("read", [30, None])
async def test_second_payment_completes_the_first(db, auto, notifier, sender, read):
    money(db, amount=30_00)
    order = await send_screenshot(db, auto, notifier, amount_egp=read)
    assert status(db, order) == S.AWAITING_PROOF
    assert "30" in sender.sent[-1][1] and "70" in sender.sent[-1][1] and not any("فريقنا" in t for _, t in sender.sent)
    assert db.one("SELECT failed_attempts FROM orders WHERE id = ?", (order,))["failed_attempts"] == 0
    second = matching(ref="700000000009", amount_egp=70)
    money(db, ref="700000000009", amount=70_00)
    await handle_proof_upload(db, auto, RealReader(second), notifier, order_id=order, telegram_user_id=111, chat_id=111, image_bytes=make_png())
    assert status(db, order) == S.CONFIRMED


async def test_short_payment_reported_after_the_picture(db, auto, notifier, sender):
    order = await send_screenshot(db, auto, notifier, amount_egp=None)
    assert status(db, order) == S.NEEDS_REVIEW
    money(db, amount=30_00)
    await settle(db, auto, notifier)
    await settle(db, auto, notifier)
    assert status(db, order) == S.AWAITING_PROOF
    assert sum("70" in t and "وصل" in t for _, t in sender.sent) == 1


async def test_the_full_deposit_after_a_short_payment_also_confirms_and_counts_everything(db, auto, notifier, sender):
    money(db, amount=30_00)
    order = await send_screenshot(db, auto, notifier, amount_egp=30)
    money(db, ref="700000000009")
    await handle_proof_upload(db, auto, RealReader(matching(ref="700000000009")), notifier, order_id=order, telegram_user_id=111,
                              chat_id=111, image_bytes=make_png())
    assert status(db, order) == S.CONFIRMED
    assert "2,320" in sender.sent[-1][1]  # 2,450 minus the 130 that arrived


async def test_one_short_transfer_cannot_be_counted_twice(db, auto, notifier):
    money(db, amount=60_00)
    order = await send_screenshot(db, auto, notifier, amount_egp=60)
    await handle_proof_upload(db, auto, RealReader(matching(amount_egp=60, ref=REF)), notifier, order_id=order, telegram_user_id=111,
                              chat_id=111, image_bytes=make_png())
    assert status(db, order) != S.CONFIRMED
