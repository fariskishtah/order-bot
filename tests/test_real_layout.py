"""The screens the InstaPay app really shows. Layout copied from real screenshots; every value is made up."""

from __future__ import annotations

import pytest

from app import rules as R
from app.analysis.local_ocr import extract_fields
from app.proofs import handle_proof_upload
from app.states import OrderStatus as S

from .conftest import StubAnalyzer, make_png, new_bound_order
from .test_rules import ctx

PHONE = "01000000000"


def screen(title="Approved Transaction", message="Your transaction was successful", extra=()):
    rows = [(title, .34, .08, .02), (message, .23, .32, .02), ("170 EGP", .33, .38, .05), ("Transfer Amount", .38, .43, .015),
            ("From", .24, .49, .015), ("someone@instapay", .24, .51, .015), ("ACCOUNT **000000", .24, .54, .015),
            ("To Instapay", .24, .60, .015), ("ت*** ج***", .24, .62, .015), (PHONE, .24, .65, .015), ("More Details", .38, .72, .015), *extra]
    return [{"text": t, "x": x, "y": y, "w": .3, "h": h} for t, x, y, h in rows]


def test_phone_is_the_recipient_and_never_the_reference():
    ex = extract_fields(screen())
    assert (ex.amount_egp, ex.recipient, ex.transaction_reference, ex.transfer_datetime, ex.transfer_status) == (170, PHONE, None, None, "success")


def test_full_receipt():
    ex = extract_fields(screen("Transaction Successful", "", [("Reference", .08, .76, .015), ("123456789012", .68, .76, .015),
                                                              ("Date:", .08, .82, .015), ("05 Mar 2026 05:49 PM", .57, .81, .015)]))
    assert ex.transaction_reference == "123456789012" and ex.transfer_datetime == "2026-03-05T17:49:00+02:00" and ex.recipient == PHONE


@pytest.mark.parametrize("title, message, extra, status", [
    ("Send Money", "", [("Confirm", .5, .91, .02)], "pending"),
    ("Declined Transaction", "The beneficiary bank is currently not available", [], "failed")])
def test_unfinished_transfers(title, message, extra, status):
    assert extract_fields(screen(title, message, extra)).transfer_status == status


def test_recipient_kinds():
    ex = extract_fields(screen())
    assert R.check_recipient(ex, ctx(expected_recipients=("shop@instapay", "+20 100 000 0000"))).outcome == "pass"
    assert R.check_recipient(ex, ctx(expected_recipients=("shop@instapay", "01000000001"))).outcome == "fail"
    assert R.check_recipient(ex, ctx(expected_recipients=("shop@instapay",))).outcome == "uncertain"


async def test_asks_once_for_the_full_receipt_then_staff(db, settings, notifier, sender):
    from dataclasses import replace
    settings.shop = replace(settings.shop, accounts=("shop@instapay", PHONE))
    order = new_bound_order(db, settings)

    async def send():
        await handle_proof_upload(db, settings, StubAnalyzer(extract_fields(screen())), notifier, order_id=order["id"],
                                  telegram_user_id=111, chat_id=111, image_bytes=make_png())
        return db.one("SELECT status, failed_attempts FROM orders WHERE id = ?", (order["id"],))

    first = await send()
    assert first["status"] == S.AWAITING_PROOF and first["failed_attempts"] == 0 and "More Details" in sender.sent[-1][1]
    assert (await send())["status"] == S.NEEDS_REVIEW


def details(headline, fee="0.5 EGP", total="3.5 EGP", order=("Fees", "Total Amount")):
    """"More Details" scrolls the screen, so the big amount is cut in half and only fee and total stay readable."""
    values = {"Fees": fee, "Total Amount": total}
    rows = [("Approved Transaction", .34, .066, .022), (headline, .4, .098, .021), ("Transfer Amount", .37, .13, .017), ("From", .24, .281, .018),
            ("someone@instapay", .24, .305, .02), ("To Instapay", .24, .389, .017), (PHONE, .24, .437, .016), ("Less Details ^", .37, .511, .019),
            (order[0], .09, .578, .016), (order[1], .09, .614, .016), (values[order[0]], .78, .574, .021), (values[order[1]], .78, .61, .021),
            ("Reference", .09, .688, .017), ("123456789012", .63, .684, .022), ("Date", .09, .725, .014), ("22 Dec 2026 09:46 PM", .57, .723, .016)]
    return [{"text": t, "x": x, "y": y, "w": .3, "h": h} for t, x, y, h in rows if t]


@pytest.mark.parametrize("order", [("Fees", "Total Amount"), ("Total Amount", "Fees")])
def test_cut_off_amount_is_total_minus_fee_and_never_the_total(order):
    ex = extract_fields(details("ULUF", order=order))
    assert (ex.amount_egp, ex.transaction_reference, ex.recipient) == (3, "123456789012", PHONE)
    assert extract_fields(details("ULUF", total="1,000.5 EGP")).amount_egp == 1000
    assert extract_fields(details("ULUF", fee="", order=order)).amount_egp is None


def test_visible_amount_must_agree_with_the_fee_and_total():
    assert extract_fields(details("3 EGP")).amount_egp == 3
    assert extract_fields(details("8 EGP")).amount_egp is None
