import json

import pytest

from app.analysis.local_ocr import extract_fields, parse_date, parse_number
from app.automation import run_staff_alerts
from app.settlement import SmsNotUnderstood, card_paid, parse_bank_sms, record_transfer, settle
from app.states import OrderStatus as S

from .conftest import StubAnalyzer, make_png, new_bound_order
from .test_automation import HEADERS, client, later  # noqa: F401
from .test_proofs import matching
from app.config import CAIRO
from app.db import utcnow
from app.proofs import handle_proof_upload

REF = "613301756820"


class RealReader(StubAnalyzer):
    mode = "local"


def lines(*items):
    return [{"text": t, "x": 0.1, "y": y, "w": 0.3, "h": h} for t, y, h in items]


@pytest.fixture
def auto(settings):
    settings.auto_confirm = True
    return settings


async def send_screenshot(db, settings, notifier, user=111, ref=REF, reader=RealReader, **kw):
    order = new_bound_order(db, settings, user_id=user, chat_id=user)
    await handle_proof_upload(db, settings, reader(matching(ref=ref, **kw)), notifier, order_id=order["id"],
                              telegram_user_id=user, chat_id=user, image_bytes=make_png())
    return order["id"]


def money(db, ref=REF, amount=100_00, at=None):
    return record_transfer(db, reference=ref, amount_piastres=amount, received_at=(at or utcnow()).isoformat())


def status(db, order_id):
    return db.one("SELECT status FROM orders WHERE id = ?", (order_id,))["status"]


@pytest.mark.parametrize("money_first", [True, False])
async def test_confirmed_once_when_screenshot_and_money_agree(db, auto, notifier, sender, money_first):
    if money_first:
        money(db)
    order = await send_screenshot(db, auto, notifier)
    if not money_first:
        assert status(db, order) == S.NEEDS_REVIEW
        money(db)
    await settle(db, auto, notifier)
    await settle(db, auto, notifier)
    assert status(db, order) == S.CONFIRMED
    assert sum("تم تأكيد طلبك" in t for _, t in sender.sent) == 1


@pytest.mark.parametrize("transfer", [None, {"amount": 99_00}, {"ref": "999999999999"}, {"at": later(days=-2)}])
async def test_good_looking_screenshot_without_matching_money_is_not_confirmed(db, auto, notifier, transfer):
    if transfer is not None:
        money(db, **transfer)
    order = await send_screenshot(db, auto, notifier)
    short = transfer == {"amount": 99_00}  # 1 pound is still missing, so the customer is asked for it
    assert status(db, order) == (S.AWAITING_PROOF if short else S.NEEDS_REVIEW)


async def test_one_transfer_pays_for_one_order(db, auto, notifier):
    money(db)
    first = await send_screenshot(db, auto, notifier, user=1)
    second = await send_screenshot(db, auto, notifier, user=2)
    assert (status(db, first), status(db, second)) == (S.CONFIRMED, S.NEEDS_REVIEW)


async def test_off_by_default_and_never_from_simulated_values(db, settings, notifier):
    money(db)
    order = await send_screenshot(db, settings, notifier)
    assert status(db, order) == S.NEEDS_REVIEW
    settings.auto_confirm = True
    money(db, ref="700000000001")
    simulated = await send_screenshot(db, settings, notifier, user=2, ref="700000000001", reader=StubAnalyzer)
    assert status(db, simulated) == S.NEEDS_REVIEW


async def test_failed_transfer_is_sent_back(db, auto, notifier):
    order = await send_screenshot(db, auto, notifier, transfer_status="failed")
    assert status(db, order) == S.AWAITING_PROOF


async def test_staff_hear_about_missing_money_only_after_the_wait(db, auto, notifier, sender):
    from app.automation import automation_since
    automation_since(db)
    auto.staff_chat_id = 999
    await send_screenshot(db, auto, notifier)
    assert (await run_staff_alerts(db, auto, notifier))["sent"] == []
    assert len((await run_staff_alerts(db, auto, notifier, later(minutes=11)))["sent"]) == 1
    assert "مفيش رسالة من البنك" in sender.sent[-1][1]


async def test_card_payment(db, settings, notifier):
    order = new_bound_order(db, settings)
    pay = dict(order_number=order["order_number"], gateway_reference="CARD-DEMO-1", amount_piastres=100_00)
    assert await card_paid(db, notifier, **{**pay, "amount_piastres": 1}) == "amount_too_low"
    assert await card_paid(db, notifier, **{**pay, "order_number": "X"}) == "unknown_order"
    assert await card_paid(db, notifier, **pay) == "confirmed"
    assert await card_paid(db, notifier, **pay) == "already_recorded"
    assert await card_paid(db, notifier, **{**pay, "gateway_reference": "CARD-DEMO-2"}) == "order_not_open"


def test_bank_sms():
    sms = f"تم استلام تحويل لحظي بمبلغ 1,250.00 جم من MONA D**** رقم مرجعي {REF} بتاريخ 22/12/2026 15:40"
    assert parse_bank_sms(sms) == {"amount_piastres": 125000, "reference": REF, "received_at": "2026-12-22T15:40:00+02:00",
                                   "sender_name": "MONA D****"}
    for bad in (f"تم خصم مبلغ 100 جم رقم مرجعي {REF} بتاريخ 22/12/2026 15:40", "تم استلام تحويل بمبلغ 100 جم"):
        with pytest.raises(SmsNotUnderstood):
            parse_bank_sms(bad)


REAL_SHAPE = ("تم إضافة تحويل لحظي لحسابكم رقم xxx0000 بمبلغ {amount} جم من MONA DEMO TEST رقم مرجعي {ref} "
              "يوم 2026-12-20 الساعه 00:27 للمزيد اتصل علي 19888")


def test_bank_sms_with_the_year_first():
    assert parse_bank_sms(REAL_SHAPE.format(amount=40, ref=REF)) == {
        "amount_piastres": 4000, "reference": REF, "received_at": "2026-12-20T00:27:00+02:00", "sender_name": "MONA DEMO TEST"}
    assert parse_bank_sms(REAL_SHAPE.format(amount="1,250.50", ref=REF))["amount_piastres"] == 125050


def test_bank_sms_endpoint(client):  # noqa: F811
    sms = f"تم استلام تحويل لحظي بمبلغ 100.00 جم من MONA D**** رقم مرجعي {REF} بتاريخ 22/12/2026 15:40"
    post = lambda: client.post("/api/automation/bank-sms", json={"text": sms}, headers=HEADERS).json()["result"]  # noqa: E731
    assert [post(), post()] == ["waiting_for_screenshot", "already_recorded"]
    assert client.post("/api/automation/bank-sms", json={"text": sms}).status_code == 401


def test_reading_an_arabic_receipt():
    ex = extract_fields(lines(("تم التحويل بنجاح", .2, .04), ("المبلغ", .28, .02), ("١٠٠.٠٠ ج.م", .32, .06), ("إلى", .44, .02),
                              ("scentmaison demo@instapay", .5, .02), ("mona.demo1@instapay", .64, .02), ("رقم المرجع", .7, .02),
                              (REF, .74, .02), ("التاريخ", .8, .02), ("١ ديسمبر ٠١:٣٤ ٢٠٢٦ م", .84, .03), ("٠.٥٠ ج.م", .9, .03)))
    assert json.loads(ex.model_dump_json(exclude={"notes"})) == {
        "amount_egp": 100, "transfer_datetime": "2026-12-01T13:34:00+02:00", "recipient": "scentmaison.demo@instapay",
        "transaction_reference": REF, "transfer_status": "success", "readable": True}


def test_recipient_is_not_guessed_without_labels():
    ex = extract_fields(lines(("100 EGP", .3, .05), ("a@instapay", .5, .02), ("scentmaison.demo@instapay", .6, .02)))
    assert ex.recipient is None


def test_numbers_and_dates():
    assert [parse_number(t) for t in ("2,450.00", "0,50", "1,850", "x")] == [2450, .5, 1850, None]
    assert parse_date("02 Dec 2026 12:05 AM").hour == 0
    assert parse_date("5 Dec 2026 07:49") is None
    assert parse_date("02/12/2026 07:49").tzinfo is CAIRO
