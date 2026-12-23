from datetime import datetime, timedelta, timezone

import pytest

from app import rules as R
from app.analysis.base import Extraction
from app.config import CAIRO
from app.money import egp_to_piastres

CREATED = datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc)


def ctx(**kw):
    base = dict(order_id=1, order_created_at=CREATED, deposit_piastres=100_00,
                expected_recipients=("scentmaison.demo@instapay",), clock_tolerance=timedelta(minutes=10),
                image_sha256="x", now=CREATED + timedelta(minutes=30))
    base.update(kw)
    return R.RuleContext(**base)


def good(**kw):
    data = dict(amount_egp=100, transfer_datetime=(CREATED + timedelta(minutes=5)).astimezone(CAIRO).isoformat(),
                recipient="scentmaison.demo@instapay", transaction_reference="IPN-1", readable=True)
    data.update(kw)
    return Extraction(**data)


# --- deposit amount ---------------------------------------------------------

@pytest.mark.parametrize("amount, outcome", [(100, "pass"), (250.5, "pass"), (99.99, "fail"), (50, "fail"), (None, "uncertain")])
def test_amount_must_cover_deposit(amount, outcome):
    assert R.check_amount(good(amount_egp=amount), ctx()).outcome == outcome


def test_amount_is_compared_in_integer_piastres():
    assert egp_to_piastres("1,250.50") == 125050
    assert egp_to_piastres("١٠٠") == 10000
    assert egp_to_piastres(0.1 + 0.2) == 30  # no float drift
    assert egp_to_piastres("abc") is None
    assert egp_to_piastres(-5) is None


# --- recipient --------------------------------------------------------------

def test_recipient_normalization_is_conservative():
    assert R.check_recipient(good(recipient="  ScentMaison.Demo@InstaPay‏ "), ctx()).outcome == "pass"
    assert R.check_recipient(good(recipient="scentmaison.demo2@instapay"), ctx()).outcome == "fail"
    assert R.check_recipient(good(recipient="scentmaison.dem@instapay"), ctx()).outcome == "fail"
    assert R.check_recipient(good(recipient="Scent M***"), ctx()).outcome == "uncertain"
    assert R.check_recipient(good(recipient=None), ctx()).outcome == "uncertain"


# --- date -------------------------------------------------------------------

def test_date_rules():
    assert R.check_date(good(), ctx()).outcome == "pass"
    # within clock tolerance before the order: still plausible
    assert R.check_date(good(transfer_datetime=(CREATED - timedelta(minutes=5)).isoformat()), ctx()).outcome == "pass"
    # clearly before the order: old transfer
    assert R.check_date(good(transfer_datetime=(CREATED - timedelta(days=2)).isoformat()), ctx()).outcome == "fail"
    # no timezone: ambiguous -> manual review, not a failure
    assert R.check_date(good(transfer_datetime="2026-12-08 20:05"), ctx()).outcome == "uncertain"
    assert R.check_date(good(transfer_datetime="yesterday"), ctx()).outcome == "uncertain"
    assert R.check_date(good(transfer_datetime=None), ctx()).outcome == "uncertain"
    # in the future beyond tolerance: uncertain (device clock), not fraud
    assert R.check_date(good(transfer_datetime=(CREATED + timedelta(hours=3)).isoformat()), ctx()).outcome == "uncertain"


# --- overall routing --------------------------------------------------------

def _overall(ex, db_conn):
    return R.overall_result(R.run_checks(db_conn, ex, ctx()))


def test_overall_result_routing(db):
    with db.connect() as conn:
        assert _overall(good(), conn) == R.MATCH
        assert _overall(good(amount_egp=20), conn) == R.MISMATCH
        assert _overall(good(recipient="someone.else@instapay"), conn) == R.MISMATCH
        assert _overall(Extraction(readable=False), conn) == R.UNREADABLE
        # a missing field is uncertainty, not a mismatch
        assert _overall(good(transaction_reference=None), conn) == R.UNCERTAIN_RESULT


def test_all_pass_message_never_claims_payment():
    assert R.ALL_PASS_SUMMARY == "Screenshot details match — payment receipt still requires staff verification."
