from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.automation import automation_since, run_expiry, run_reminders, run_staff_alerts
from app.db import utcnow
from app.main import create_app
from app.notifier import Notifier, UnavailableSender
from app.proofs import handle_proof_upload
from app.states import OrderStatus as S

from .conftest import StubAnalyzer, make_png, new_bound_order
from .test_proofs import matching
from .test_staff_and_web import order_needing_review, status

ORDER = {"external_id": "web-1", "name": "عميل تجريبي", "phone": "01012345678",
         "address": "عنوان تجريبي للاختبار، القاهرة", "items": [{"sku": "SM-OUD-100", "quantity": 1}]}
HEADERS = {"X-API-Key": "k"}
URL = "/api/automation/orders"


def later(**kw):
    return utcnow() + timedelta(**kw)


@pytest.fixture
def client(settings):
    settings.automation_api_key = "k"
    settings.telegram_bot_username = "demo_bot"
    with TestClient(create_app(settings, start_telegram=False)) as c:
        yield c


def test_api_key_is_required(client, settings):
    assert client.post(URL, json=ORDER).status_code == 401
    assert client.post(URL, json=ORDER, headers={"X-API-Key": "bad"}).status_code == 401
    settings.automation_api_key = ""
    assert client.post(URL, json=ORDER, headers={"X-API-Key": ""}).status_code == 503


def test_repeated_webhook_creates_one_order(client, db):
    first = client.post(URL, json=ORDER, headers=HEADERS).json()
    second = client.post(URL, json=ORDER, headers=HEADERS).json()
    assert first["telegram_link"].startswith("https://t.me/demo_bot?start=")
    assert (first["duplicate"], second["duplicate"]) == (False, True)
    assert first["order_number"] == second["order_number"]
    assert db.one("SELECT COUNT(*) AS n FROM orders")["n"] == 1


@pytest.mark.parametrize("change", [{"phone": "123"}, {"items": []}, {"items": [{"sku": "SM-OUD-100", "quantity": 99}]},
                                    {"items": [*ORDER["items"], {"sku": "NOPE", "quantity": 1}]}])
def test_bad_orders_are_rejected(client, db, change):
    assert client.post(URL, json={**ORDER, **change}, headers=HEADERS).status_code == 422
    assert db.one("SELECT COUNT(*) AS n FROM orders")["n"] == 0


async def test_reminder_is_sent_once_and_only_when_due(db, settings, notifier, sender):
    automation_since(db)
    order = new_bound_order(db, settings)
    assert (await run_reminders(db, settings, notifier, later(minutes=44)))["sent"] == []
    assert (await run_reminders(db, settings, notifier, later(minutes=46)))["sent"] == [order["order_number"]]
    assert (await run_reminders(db, settings, notifier, later(minutes=60)))["sent"] == []
    assert len(sender.sent) == 1


async def test_failed_reminder_is_retried_a_limited_number_of_times(db, settings, notifier, sender):
    automation_since(db)
    new_bound_order(db, settings)
    sender.fail = True
    for _ in range(6):
        await run_reminders(db, settings, notifier, later(hours=1))
    assert db.one("SELECT attempts FROM notifications")["attempts"] == 3


async def test_expiry_cancels_and_tells_the_customer_once(db, settings, notifier, sender):
    automation_since(db)
    order = new_bound_order(db, settings)
    assert (await run_expiry(db, settings, notifier, later(hours=23)))["cancelled"] == []
    assert (await run_expiry(db, settings, notifier, later(hours=25)))["cancelled"] == [order["order_number"]]
    assert (await run_expiry(db, settings, notifier, later(hours=26)))["cancelled"] == []
    assert status(db, order["id"]) == S.CANCELLED
    assert len(sender.sent) == 1


async def test_expiry_never_cancels_an_order_that_has_a_screenshot(db, settings, notifier, sender):
    automation_since(db)
    settings.staff_chat_id = 999
    order = new_bound_order(db, settings)
    await handle_proof_upload(db, settings, StubAnalyzer(matching(amount_egp=1)), notifier, order_id=order["id"],
                              telegram_user_id=111, chat_id=111, image_bytes=make_png())
    assert status(db, order["id"]) == S.AWAITING_PROOF
    assert (await run_expiry(db, settings, notifier, later(hours=48)))["cancelled"] == []
    assert (await run_staff_alerts(db, settings, notifier, later(hours=48)))["sent"] == [order["order_number"]]


async def test_orders_from_before_automation_are_untouched(db, settings, notifier, sender):
    order = new_bound_order(db, settings)
    db.set_setting("automation_since", later(seconds=5).isoformat(timespec="seconds"))
    await run_reminders(db, settings, notifier, later(days=9))
    await run_expiry(db, settings, notifier, later(days=9))
    assert status(db, order["id"]) == S.AWAITING_PROOF
    assert sender.sent == []


async def test_staff_alert_once_per_screenshot(db, settings, notifier, sender):
    automation_since(db)
    settings.staff_chat_id = 999
    order = await order_needing_review(db, settings, notifier)
    assert (await run_staff_alerts(db, settings, notifier))["sent"] == [order["order_number"]]
    assert (await run_staff_alerts(db, settings, notifier))["sent"] == []
    assert [c for c, _ in sender.sent].count(999) == 1
    assert status(db, order["id"]) == S.NEEDS_REVIEW


async def test_nothing_runs_while_telegram_is_off(db, settings):
    automation_since(db)
    order = new_bound_order(db, settings)
    off = Notifier(db, UnavailableSender())
    for job in (run_reminders, run_expiry, run_staff_alerts):
        assert "skipped" in await job(db, settings, off, later(days=2))
    assert status(db, order["id"]) == S.AWAITING_PROOF
