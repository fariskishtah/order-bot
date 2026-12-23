import re

import pytest
from fastapi.testclient import TestClient

from app.demo import reset_demo, seed
from app.main import create_app
from app.orders import ActionRejected, staff_cancel_order, staff_confirm_payment, staff_reject_proof
from app.proofs import handle_proof_upload
from app.states import OrderStatus as S

from .conftest import StubAnalyzer, make_png, new_bound_order
from .test_proofs import matching


async def order_needing_review(db, settings, notifier, user_id=111):
    order = new_bound_order(db, settings, user_id=user_id, chat_id=user_id)
    await handle_proof_upload(db, settings, StubAnalyzer(matching(ref=f"IPN-{user_id}")), notifier, order_id=order["id"],
                              telegram_user_id=user_id, chat_id=user_id, image_bytes=make_png())
    return order


def status(db, order_id):
    return db.one("SELECT status FROM orders WHERE id = ?", (order_id,))["status"]


async def test_confirmation_requires_staff_verification_checkbox(db, settings, notifier):
    order = await order_needing_review(db, settings, notifier)
    with pytest.raises(ActionRejected):
        await staff_confirm_payment(db, notifier, order["id"], verified_receipt=False, staff="t")
    assert status(db, order["id"]) == S.NEEDS_REVIEW
    await staff_confirm_payment(db, notifier, order["id"], verified_receipt=True, staff="t")
    assert status(db, order["id"]) == S.CONFIRMED
    event = db.one("SELECT * FROM audit_events WHERE event_type = 'payment_confirmed'")
    assert "verified_transfer_received_in_account" in event["details"]


async def test_repeated_confirm_is_rejected_and_sends_once(db, settings, notifier, sender):
    order = await order_needing_review(db, settings, notifier)
    await staff_confirm_payment(db, notifier, order["id"], verified_receipt=True, staff="t")
    with pytest.raises(ActionRejected):
        await staff_confirm_payment(db, notifier, order["id"], verified_receipt=True, staff="t")
    confirmations = [t for _, t in sender.sent if "تم تأكيد طلبك بنجاح" in t]
    assert len(confirmations) == 1


async def test_cannot_confirm_before_any_proof(db, settings, notifier):
    order = new_bound_order(db, settings)
    with pytest.raises(ActionRejected):
        await staff_confirm_payment(db, notifier, order["id"], verified_receipt=True, staff="t")
    assert status(db, order["id"]) == S.AWAITING_PROOF


async def test_failed_notification_preserves_confirmed_state_and_can_be_retried(db, settings, notifier, sender):
    order = await order_needing_review(db, settings, notifier)
    sender.fail = True
    await staff_confirm_payment(db, notifier, order["id"], verified_receipt=True, staff="t")
    assert status(db, order["id"]) == S.CONFIRMED
    failed = db.one("SELECT * FROM notifications WHERE kind = 'order_confirmed'")
    assert failed["status"] == "failed" and "outage" in failed["last_error"]
    sender.fail = False
    outcome = await notifier.retry(failed["id"])
    assert outcome.status == "sent"
    row = db.one("SELECT * FROM notifications WHERE id = ?", (failed["id"],))
    assert row["status"] == "sent" and row["attempts"] == 2
    # retrying a sent notification does nothing
    assert (await notifier.retry(failed["id"])).status == "sent"
    assert status(db, order["id"]) == S.CONFIRMED


async def test_reject_proof_does_not_cancel_or_mark_paid(db, settings, notifier):
    order = await order_needing_review(db, settings, notifier)
    with pytest.raises(ActionRejected):
        await staff_reject_proof(db, notifier, order["id"], reason="", staff="t")
    await staff_reject_proof(db, notifier, order["id"], reason="رقم العملية مش باين", staff="t")
    row = db.one("SELECT * FROM orders WHERE id = ?", (order["id"],))
    assert row["status"] == S.AWAITING_PROOF and row["confirmed_at"] is None and row["cancelled_at"] is None
    assert db.one("SELECT review_status FROM payment_proofs")["review_status"] == "REJECTED"


async def test_cancel_is_separate_and_explicit(db, settings, notifier):
    order = await order_needing_review(db, settings, notifier)
    with pytest.raises(ActionRejected):
        await staff_cancel_order(db, notifier, order["id"], reason="", confirmed=False, staff="t")
    await staff_cancel_order(db, notifier, order["id"], reason="طلب العميل", confirmed=True, staff="t")
    assert status(db, order["id"]) == S.CANCELLED
    with pytest.raises(ActionRejected):
        await staff_cancel_order(db, notifier, order["id"], reason="", confirmed=True, staff="t")


def test_reset_only_touches_demo_records(db, settings):
    seed(db, settings)
    with db.transaction() as conn:
        conn.execute("INSERT INTO orders(order_number, start_token, view_token, customer_name, phone, address, "
                     "total_piastres, deposit_piastres, status, is_demo, created_at, updated_at) VALUES "
                     "('KEEP-1','t1','v1','x','01000000000','addr', 100, 100, 'AWAITING_PROOF', 0, '2026-01-01T00:00:00+00:00', "
                     "'2026-01-01T00:00:00+00:00')")
    unrelated = settings.uploads_dir / "not-a-demo-file.txt"
    unrelated.write_text("keep me")
    result = reset_demo(db, settings)
    assert result["orders"] == 2 and result["files"] == 1
    assert [r["order_number"] for r in db.all("SELECT order_number FROM orders")] == ["KEEP-1"]
    assert unrelated.exists()


# --- HTTP layer ---------------------------------------------------------------

def _csrf(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


@pytest.fixture
def client(settings):
    app = create_app(settings, start_telegram=False)
    with TestClient(app) as c:
        yield c


def _login(client):
    token = _csrf(client.get("/admin/login").text)
    r = client.post("/admin/login", data={"password": "test-password", "csrf": token}, follow_redirects=False)
    assert r.status_code == 303
    return _csrf(client.get("/admin").text)


def test_admin_routes_require_login(client):
    for path in ["/admin", "/admin/demo", "/admin/orders/1", "/admin/proofs/1/image", "/admin/fixtures/01_matching_transfer.png"]:
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/admin/login", path


def test_wrong_password_is_refused(client):
    token = _csrf(client.get("/admin/login").text)
    r = client.post("/admin/login", data={"password": "nope", "csrf": token})
    assert "كلمة السر غلط" in r.text
    assert client.get("/admin", follow_redirects=False).status_code == 303


def test_checkout_creates_order_and_deep_link(client, settings):
    client.app.state.bot_username = "ScentMaisonDemoBot"
    r = client.post("/checkout", data={"name": "منى", "phone": "01012345678", "address": "١٢ شارع تجريبي، القاهرة",
                                       "qty_SM-OUD-100": "1", "qty_SM-ROSE-75": "2"}, follow_redirects=True)
    assert r.status_code == 200
    m = re.search(r'https://t\.me/ScentMaisonDemoBot\?start=([A-Za-z0-9_-]+)', r.text)
    assert m
    db = client.app.state.deps.db
    order = db.one("SELECT * FROM orders")
    assert order["start_token"] == m.group(1)
    assert order["total_piastres"] == 2_450_00 + 2 * 1_850_00
    assert order["deposit_piastres"] == 100_00
    assert order["status"] == S.AWAITING_CUSTOMER_START


def test_checkout_validation_errors(client):
    r = client.post("/checkout", data={"name": "", "phone": "123", "address": "x"})
    assert "رقم موبايل مصري" in r.text and "اختار منتج" in r.text


async def test_confirm_via_http_requires_checkbox_and_csrf(client, settings):
    deps = client.app.state.deps
    order = await order_needing_review(deps.db, settings, deps.notifier)
    token = _login(client)
    # missing CSRF -> 403
    assert client.post(f"/admin/orders/{order['id']}/confirm", data={"verified_receipt": "yes"}).status_code == 403
    # no checkbox -> refused, state unchanged
    client.post(f"/admin/orders/{order['id']}/confirm", data={"csrf": token})
    assert status(deps.db, order["id"]) == S.NEEDS_REVIEW
    # with checkbox -> confirmed (Telegram is off in tests, so the notification is recorded as failed)
    r = client.post(f"/admin/orders/{order['id']}/confirm", data={"csrf": token, "verified_receipt": "yes"})
    assert r.status_code == 200
    assert status(deps.db, order["id"]) == S.CONFIRMED
    assert "إعادة الإرسال" in r.text


def test_dashboard_and_demo_pages_render(client, settings):
    _login(client)
    seed(client.app.state.deps.db, settings)
    r = client.get("/admin")
    assert "Demo: simulated extraction" in r.text and "إجمالي الطلبات التجريبية" in r.text
    order_id = client.app.state.deps.db.one("SELECT id FROM orders WHERE status = 'CONFIRMED'")["id"]
    detail = client.get(f"/admin/orders/{order_id}")
    assert detail.status_code == 200 and "سجل الأحداث" in detail.text
    proof_id = client.app.state.deps.db.one("SELECT id FROM payment_proofs")["id"]
    img = client.get(f"/admin/proofs/{proof_id}/image")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert client.get("/admin/demo").status_code == 200
    assert client.get("/admin/fixtures/..%2F..%2Fapp%2Fconfig.py").status_code == 404
