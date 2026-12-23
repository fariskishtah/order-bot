"""Bank messages worded differently from the first shop's bank. Wording from open-source Egyptian projects; names and numbers are made up."""
import os
from datetime import datetime, timedelta

import pytest

from app.automation import run_digest
from app.bank_inbox import read_inbox, read_message
from app.config import CAIRO
from app.db import utcnow
from app.settlement import SmsNotUnderstood, SmsUnreadable, parse_bank_sms, record_transfer, settle
from app.states import OrderStatus as S

from .test_bank_inbox import inbox  # noqa: F401
from .test_matching import HIDDEN, auto  # noqa: F401
from .test_phone_bank import phone  # noqa: F401
from .test_settlement import send_screenshot, status

NOW = datetime(2026, 12, 22, 18, 20, tzinfo=CAIRO)
NAME, REF = "وردة ردينة عكاشة", "700000000001"
WALLET = "تم استلام مبلغ 100 جنيه من رقم 01000000000 المسجل بإسم {name} على رقم محفظتك 01000000001. رصيدك الحالي: 900 جنيه تاريخ العملية: 18:05 {day} رقم العملية: {ref}"


@pytest.mark.parametrize("text", [
    f"تم إضافة تحويل لحظي لبطاقتكم مسبقة الدفع بمبلغ 100.00 جم من {NAME} رقم مرجعي {REF} يوم 22-12 الساعة 18:05",
    f"تم اضافة تحويل لحظي بمبلغ 100 جم من {NAME} رقم مرجعي {REF} بتاريخ 22/12/26 18:05",
    WALLET.format(name=NAME, day="26-12-22", ref=REF),
])
def test_other_wordings(text):
    assert parse_bank_sms(text, NOW) == {"amount_piastres": 100_00, "reference": REF, "sender_name": NAME,
                                         "received_at": "2026-12-22T18:05:00+02:00"}


@pytest.mark.parametrize("day, now, expected", [
    ("31-12", datetime(2027, 1, 1, 0, 5, tzinfo=CAIRO), "2026-12-31"),  # read after midnight on New Year
    ("25-12-26", datetime(2026, 12, 25, 19, 0, tzinfo=CAIRO), "2026-12-25"),
])
def test_unclear_day_is_the_nearest_one(day, now, expected):
    text = f"تم إضافة تحويل لحظي بمبلغ 100 جم من {NAME} رقم مرجعي {REF} يوم {day} الساعة 18:05"
    assert parse_bank_sms(text, now)["received_at"].startswith(expected)


def test_no_date_means_now():
    text = f"تم إضافة مبلغ 100.00 ج.م. إلى حسابك **1234 عبر إنستاباي من someone@instapay. الرصيد المتاح 900.00 ج.م. رقم مرجعي {REF}"
    got = parse_bank_sms(text, NOW)
    assert (got["amount_piastres"], got["reference"], got["received_at"]) == (100_00, REF, NOW.isoformat())


@pytest.mark.parametrize("text", [f"تم خصم مبلغ 100 جم من بطاقتكم رقم مرجعي {REF} يوم 22-12 الساعة 18:05", "رمز التحقق 123456 لا تشاركه مع احد"])
def test_other_messages_are_still_not_money(text):
    with pytest.raises(SmsNotUnderstood) as caught:
        parse_bank_sms(text, NOW)
    assert not isinstance(caught.value, SmsUnreadable)


async def test_staff_hear_about_money_we_could_not_read(db, auto, notifier, sender, inbox):  # noqa: F811
    auto.staff_chat_id = 999
    for n in range(2):
        (inbox / f"{n}.txt").write_text(f"تم إضافة مبلغ 100 جم إلى حسابك من {NAME}", encoding="utf-8")
    (inbox / "x.txt").write_text("تم خصم مبلغ 50 جم", encoding="utf-8")
    await read_inbox(db, auto, notifier)
    told = [t for c, t in sender.sent if c == 999]
    assert len(told) == 1 and "رسالة من البنك" in told[0] and NAME not in told[0]


# --- CIB, Mashreq, National Bank and Banque Misr, as github.com/sarim2000/pennywiseai-tracker reads them ---

CIB = ("يرجى العلم انه تم تنفيذ تحويل لحظي بمبلغ {amount} جم إلى حسابك المنتهي بـ ********1234 من {name} برقم مرجعي a1b2c3d4 "
       "بتاريخ 22-12-2026 18:05 للمزيد، برجاء الاتصال بـ 19666")
MASHREQ = ("لقد استقبلت تحويل لحظي على  1234 بمبلغ {amount} جم عبر IPN من {name} يوم  22-12-2026 الساعة  18:05 "
           "رقم المعاملة a1b2c3d4 للمساعدة www.mashreq.com/mashreqipn")
NBE = "تم إضافة تحويل لحظي لحسابكم رقم 1234 بمبلغ {amount} جم من {name} رقم مرجعي 123456789012 يوم 12-22 الساعة 18:05 للمزيد اتصل بـ 10000"
MISR = "تم اضافة مبلغ {amount}EGP      الى حساب رقم xxx1234      فى 22-DEC-2026  عن طريق التحويل اللحظي"  # no number, name or time


@pytest.mark.parametrize("wording, reference", [(CIB, "a1b2c3d4"), (MASHREQ, "a1b2c3d4"), (NBE, "123456789012")])
def test_money_in_from_other_banks(wording, reference):
    assert parse_bank_sms(wording.format(amount="1,500.37", name=NAME), NOW) == {
        "amount_piastres": 1500_37, "reference": reference, "sender_name": NAME, "received_at": "2026-12-22T18:05:00+02:00"}


@pytest.mark.parametrize("text", [
    "يرجى العلم انه تم تنفيذ تحويل لحظي بمبلغ 3000.00 جم من حسابك المنتهي بـ ********1234 برقم مرجعي b2c3d4e5 بتاريخ 22-12-2026 18:05",
    "يرجى العلم أنه تم خصم مبلغ EGP 2500.00 من حساب ********1234 عبر شبكة المدفوعات اللحظية (IPN) بتاريخ 22-12-2026 18:05 إلى JOHN DOE برقم مرجعي FT26005ABCD1",
    "قمت بتحويل لحظي من 1234  بمبلغ 750.50 جم عبر IPN يوم  22-12-2026 الساعة 18:05 رقم المعاملة 9f8e7d6c",
    "تم تحويل مبلغ 1250EGP      من حساب رقم xxx1234       فى 22-DEC-2026  عن طريق التحويل اللحظي",
    "لم يتم اضافة مبلغ 2500EGP      الى حساب رقم xxx1234      فى 22-DEC-2026  عن طريق التحويل اللحظي",
    "لم يتم تنفيذ تحويل لحظي بمبلغ 1500.00 جم إلى حسابك المنتهي بـ ********1234 برقم مرجعي b2c3d4e5",
    "تم استلام طلب تحويل أموال  إلى EGP 1500 برقم مرجعي MAC1234567890123. اذا لم تتقدم بهذا الطلب، يرجى  التواصل  معنا",  # the owner sends money
    "تم استلام الطلب لرد مبلغ من NETFLIX.COM بقيمة USD -15.99 وسيتم اضافته للبطاقة الائتمانية # 4321 بمجرد استلام المبلغ من التاجر.",
])
def test_their_other_messages_are_not_money(text):
    with pytest.raises(SmsNotUnderstood) as caught:
        parse_bank_sms(text, NOW)
    assert not isinstance(caught.value, SmsUnreadable)


@pytest.mark.parametrize("day, now", [("12-05", datetime(2026, 12, 5, 18, 6, tzinfo=CAIRO)), ("05-12", datetime(2026, 12, 5, 18, 6, tzinfo=CAIRO)),
                                      ("01-02", datetime(2027, 1, 2, 18, 6, tzinfo=CAIRO))])
def test_month_first_or_day_first(day, now):
    assert parse_bank_sms(NBE.format(amount=100, name=NAME).replace("12-22", day), now)["received_at"][:16] == now.strftime("%Y-%m-%dT18:05")


@pytest.mark.parametrize("wording", [CIB, MASHREQ, NBE, MISR])
def test_only_our_own_account_in_every_wording(settings, wording):
    settings.bank_sms_account, text = "1234", wording.format(amount=100, name=NAME)
    assert read_message("", text, settings, NOW)["amount_piastres"] == 100_00
    for other in ("9999", "12345", "51234"):
        with pytest.raises(SmsNotUnderstood):
            read_message("", text.replace("1234 ", f"{other} "), settings, NOW)


# --- a bank that writes no transfer number: the moment the phone got the message tells two messages apart ---

def saved(inbox, name, text, minutes_ago):  # noqa: F811
    file, at = inbox / name, (utcnow() - timedelta(minutes=minutes_ago)).timestamp()
    file.write_text(text, encoding="utf-8")
    os.utime(file, (at, at))


async def test_messages_without_a_number(db, auto, notifier, inbox):  # noqa: F811
    text = MISR.format(amount=100)
    saved(inbox, "a.txt", text, 30)
    saved(inbox, "b.txt", text, 10)  # another customer paid the same
    await read_inbox(db, auto, notifier)
    rows = db.all("SELECT * FROM received_transfers ORDER BY received_at")
    assert [r["amount_piastres"] for r in rows] == [100_00, 100_00]
    assert [round((utcnow() - datetime.fromisoformat(r["received_at"])).total_seconds() / 60) for r in rows] == [30, 10]
    saved(inbox, "a again.txt", text, 30)  # the same message once more
    await read_inbox(db, auto, notifier)
    assert db.one("SELECT COUNT(*) AS n FROM received_transfers")["n"] == 2


async def test_money_without_a_number_confirms_and_shows_no_invented_one(db, auto, notifier, sender, inbox):  # noqa: F811
    auto.staff_chat_id = 999
    order = await send_screenshot(db, auto, notifier, **HIDDEN)
    saved(inbox, "a.txt", MISR.format(amount=100), 0)
    assert len(await read_inbox(db, auto, notifier)) == 1 and status(db, order) == S.CONFIRMED
    await run_digest(db, auto, notifier)
    number = db.one("SELECT reference_norm AS r FROM received_transfers")["r"]
    lines = [line for c, t in sender.sent if c == 999 for line in t.splitlines() if "SM-" in line and "100 ج.م" in line]
    assert lines and not any(number[-4:] in line or "…" in line for line in lines)


def test_without_a_number_the_message_must_be_about_an_instant_transfer():
    for text in ("تم إضافة مبلغ 100 جم إلى حسابك", "credited and charged EGP 5 via IPN"):
        with pytest.raises(SmsUnreadable):
            parse_bank_sms(text, NOW)
    with pytest.raises(SmsUnreadable):  # nobody knows when it came, so a repeated message could count twice
        parse_bank_sms(MISR.format(amount=100))


# --- the bank's number is not InstaPay's, so a number on the picture says nothing about the bank's message ---

def cib_money(db, *, name="", at=None, ref="a1b2c3d4"):
    return record_transfer(db, reference=ref, amount_piastres=100_00, received_at=(at or utcnow()).isoformat(), sender_name=name)


@pytest.mark.parametrize("money_first", [True, False])
async def test_a_picture_with_a_number_is_matched_by_amount_and_time(db, auto, notifier, money_first):
    if money_first:
        cib_money(db)
    order = await send_screenshot(db, auto, notifier, transfer_status="success")
    if not money_first:
        assert status(db, order) != S.CONFIRMED
        cib_money(db)
        await settle(db, auto, notifier)
    assert status(db, order) == S.CONFIRMED


async def test_two_pictures_with_numbers_and_one_transfer_are_for_staff(db, auto, notifier):
    first = await send_screenshot(db, auto, notifier, user=1, ref="700000000001", transfer_status="success")
    second = await send_screenshot(db, auto, notifier, user=2, ref="700000000002", transfer_status="success")
    cib_money(db)
    await settle(db, auto, notifier)
    assert S.CONFIRMED not in (status(db, first), status(db, second))


async def test_the_name_decides_between_two_pictures_with_numbers(db, auto, notifier):
    first = await send_screenshot(db, auto, notifier, user=1, ref="700000000001", transfer_status="success")
    second = await send_screenshot(db, auto, notifier, user=2, ref="700000000002", transfer_status="success")
    with db.transaction() as conn:
        conn.execute("UPDATE orders SET customer_name = ? WHERE id = ?", ("منى سعيد", second))
    cib_money(db, name="منى سعيد كامل")
    await settle(db, auto, notifier)
    assert (status(db, first), status(db, second)) == (S.NEEDS_REVIEW, S.CONFIRMED)


# --- the same through the Android phone ---

def test_the_phones_stamp_tells_messages_without_a_number_apart(db, phone):  # noqa: F811
    text, now = MISR.format(amount=100), int(utcnow().timestamp() * 1000)
    assert phone(text, stamp=now - 600_000).json() == {"result": "recorded"}
    assert phone(text, stamp=now - 600_000).json() == {"result": "already_recorded"}  # sent again after a lost answer
    assert phone(text, stamp=now).json() == {"result": "recorded"}
    for wrong in (None, "x", 10**20, now - 90 * 86_400_000):
        assert phone(text, stamp=wrong).json() == {"result": "ignored"}


@pytest.mark.parametrize("text", ["تم إضافة مبلغ 15 EGP إلى حسابك عبر انستاباي في 22-DEC-2026 18:05", "You have received 15.00 EGP from JANE DOE via InstaPay"])
def test_a_named_month_and_an_amount_before_the_currency(text):
    got = parse_bank_sms(text, NOW)
    assert (got["amount_piastres"], got["received_at"][:10]) == (15_00, "2026-12-22")


def test_what_is_left_in_the_account_is_never_the_amount():
    with pytest.raises(SmsUnreadable):
        parse_bank_sms(f"تم إضافة تحويل لحظي إلى حسابك. الرصيد المتاح 900.00 جم رقم مرجعي {REF}", NOW)
