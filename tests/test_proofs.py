from datetime import timedelta

import anthropic
import httpx
import pytest

from app import rules as R
from app.analysis.anthropic_vision import AnthropicVisionAnalyzer
from app.analysis.base import Extraction
from app.analysis.simulation import SCENARIO_SETTING_KEY, SimulationAnalyzer
from app.config import CAIRO
from app.db import utcnow
from app.demo import seed
from app.orders import staff_confirm_payment
from app.proofs import handle_proof_upload
from app.states import OrderStatus as S

from .conftest import StubAnalyzer, make_png, new_bound_order


def matching(ref="IPN-111", **kw):
    data = dict(amount_egp=100, transfer_datetime=utcnow().astimezone(CAIRO).isoformat(),
                recipient="scentmaison.demo@instapay", transaction_reference=ref, readable=True)
    data.update(kw)
    return Extraction(**data)


async def upload(db, settings, analyzer, notifier, order, image, user_id=111):
    return await handle_proof_upload(db, settings, analyzer, notifier, order_id=order["id"], telegram_user_id=user_id,
                                     chat_id=user_id, image_bytes=image)


def status(db, order):
    return db.one("SELECT status FROM orders WHERE id = ?", (order["id"],))["status"]


def checks(db, proof_id):
    return {r["check_key"]: r["outcome"] for r in db.all("SELECT * FROM rule_checks WHERE proof_id = ?", (proof_id,))}


async def test_matching_screenshot_still_needs_staff(db, settings, notifier):
    order = new_bound_order(db, settings)
    out = await upload(db, settings, StubAnalyzer(matching()), notifier, order, make_png())
    assert out.result == R.MATCH
    assert status(db, order) == S.NEEDS_REVIEW  # never CONFIRMED automatically
    proof = db.one("SELECT * FROM payment_proofs WHERE id = ?", (out.proof_id,))
    assert proof["review_status"] == "PENDING"
    assert (settings.uploads_dir / proof["stored_filename"]).is_file()
    assert proof["sha256"] and len(proof["sha256"]) == 64


async def test_duplicate_reference_across_orders_is_detected_from_database(db, settings, notifier):
    a = new_bound_order(db, settings, user_id=1, chat_id=1)
    b = new_bound_order(db, settings, user_id=2, chat_id=2)
    await upload(db, settings, StubAnalyzer(matching(ref="IPN-777")), notifier, a, make_png(), user_id=1)
    out = await upload(db, settings, StubAnalyzer(matching(ref="ipn 777")), notifier, b, make_png(), user_id=2)
    assert checks(db, out.proof_id)["reference_unique"] == "fail"
    assert out.result == R.FLAGGED
    assert status(db, b) == S.NEEDS_REVIEW  # human decides; customer is not accused


async def test_reused_reference_scenario_uses_seeded_record(db, settings, notifier):
    seed(db, settings)
    db.set_setting(SCENARIO_SETTING_KEY, "reused_reference")
    order = new_bound_order(db, settings)
    out = await upload(db, settings, SimulationAnalyzer(db), notifier, order, make_png())
    assert checks(db, out.proof_id)["reference_unique"] == "fail"
    assert out.result == R.FLAGGED


async def test_duplicate_image_across_orders_is_detected(db, settings, notifier):
    a = new_bound_order(db, settings, user_id=1, chat_id=1)
    b = new_bound_order(db, settings, user_id=2, chat_id=2)
    image = make_png()
    await upload(db, settings, StubAnalyzer(matching(ref="IPN-A")), notifier, a, image, user_id=1)
    out = await upload(db, settings, StubAnalyzer(matching(ref="IPN-B")), notifier, b, image, user_id=2)
    assert checks(db, out.proof_id)["image_unique"] == "fail"
    assert out.result == R.FLAGGED


async def test_same_image_same_order_returns_existing_result(db, settings, notifier, sender):
    order = new_bound_order(db, settings)
    analyzer = StubAnalyzer(matching())
    image = make_png()
    first = await upload(db, settings, analyzer, notifier, order, image)
    sent_after_first = len(sender.sent)
    second = await upload(db, settings, analyzer, notifier, order, image)
    third = await upload(db, settings, analyzer, notifier, order, image)
    assert second.kind == third.kind == "same_image"
    assert second.proof_id == third.proof_id == first.proof_id
    assert second.result == first.result
    assert analyzer.calls == 1
    assert db.one("SELECT COUNT(*) n FROM payment_proofs")["n"] == 1
    assert db.one("SELECT COUNT(*) n FROM rule_checks WHERE proof_id = ?", (first.proof_id,))["n"] == 7
    # one short "already received" acknowledgement at most, no repeated review notifications
    assert len(sender.sent) == sent_after_first + 1


async def test_clear_mismatch_allows_retry_then_hands_off_to_staff(db, settings, notifier, sender):
    order = new_bound_order(db, settings)
    low = StubAnalyzer(matching(amount_egp=50))
    out1 = await upload(db, settings, low, notifier, order, make_png())
    assert out1.result == R.MISMATCH and status(db, order) == S.AWAITING_PROOF
    assert "أقل من العربون" in sender.sent[-1][1]
    out2 = await upload(db, settings, low, notifier, order, make_png())
    assert out2.result == R.MISMATCH
    row = db.one("SELECT * FROM orders WHERE id = ?", (order["id"],))
    assert row["status"] == S.NEEDS_REVIEW and row["needs_staff_contact"] == 1 and row["failed_attempts"] == 2


async def test_confirmed_order_is_not_reopened_by_upload(db, settings, notifier):
    order = new_bound_order(db, settings)
    await upload(db, settings, StubAnalyzer(matching()), notifier, order, make_png())
    await staff_confirm_payment(db, notifier, order["id"], verified_receipt=True, staff="t")
    out = await upload(db, settings, StubAnalyzer(matching(ref="IPN-NEW")), notifier, order, make_png())
    assert out.kind == "order_confirmed"
    assert status(db, order) == S.CONFIRMED
    assert db.one("SELECT COUNT(*) n FROM payment_proofs")["n"] == 1


async def test_invalid_image_is_rejected_without_state_change(db, settings, notifier):
    order = new_bound_order(db, settings)
    out = await upload(db, settings, StubAnalyzer(matching()), notifier, order, b"%PDF-1.4 not an image")
    assert out.kind == "rejected_image"
    assert status(db, order) == S.AWAITING_PROOF
    settings.max_upload_bytes = 10
    out = await upload(db, settings, StubAnalyzer(matching()), notifier, order, make_png())
    assert out.kind == "rejected_image"


async def test_simulation_without_selected_scenario_goes_to_manual_review(db, settings, notifier):
    order = new_bound_order(db, settings)
    out = await upload(db, settings, SimulationAnalyzer(db), notifier, order, make_png())
    proof = db.one("SELECT * FROM payment_proofs WHERE id = ?", (out.proof_id,))
    assert proof["analysis_status"] == "not_configured" and proof["extraction_json"] is None
    assert status(db, order) == S.NEEDS_REVIEW


# --- real vision adapter (mocked; no network) --------------------------------

class _FailingMessages:
    def __init__(self, exc):
        self.exc = exc

    def parse(self, **kwargs):
        raise self.exc


class _FakeClient:
    def __init__(self, exc):
        self.messages = _FailingMessages(exc)


_request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")


@pytest.mark.parametrize("exc", [
    anthropic.APITimeoutError(request=_request),
    anthropic.APIConnectionError(request=_request),
    ValueError("invalid JSON"),
])
async def test_vision_failure_routes_to_manual_review_without_simulated_fallback(db, settings, notifier, exc):
    order = new_bound_order(db, settings)
    analyzer = AnthropicVisionAnalyzer("key", "claude-opus-5-5", 5, client=_FakeClient(exc))
    out = await upload(db, settings, analyzer, notifier, order, make_png())
    proof = db.one("SELECT * FROM payment_proofs WHERE id = ?", (out.proof_id,))
    assert proof["analysis_mode"] == "anthropic"
    assert proof["analysis_status"] == "failed"
    assert proof["extraction_json"] is None  # nothing invented
    assert out.result == R.ANALYSIS_FAILED
    assert status(db, order) == S.NEEDS_REVIEW


async def test_vision_success_uses_structured_output(db, settings, notifier):
    class _Resp:
        stop_reason = "end_turn"
        parsed_output = matching(ref="IPN-REAL-1")

    class _Messages:
        def __init__(self):
            self.kwargs = None

        def parse(self, **kwargs):
            self.kwargs = kwargs
            return _Resp()

    client = type("C", (), {})()
    client.messages = _Messages()
    analyzer = AnthropicVisionAnalyzer("key", "claude-opus-5-5", 5, client=client)
    order = new_bound_order(db, settings)
    out = await upload(db, settings, analyzer, notifier, order, make_png())
    assert out.result == R.MATCH
    assert client.messages.kwargs["output_format"] is Extraction
    assert "untrusted" in client.messages.kwargs["system"]
    assert status(db, order) == S.NEEDS_REVIEW
