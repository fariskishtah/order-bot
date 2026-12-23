"""InstaPay through Kashier. A fake Kashier answers over HTTP; signatures and rules are the real code."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import kashier as K
from app import messages_ar as M
from app import payments as P
from app.assistant import CustomerTools
from app.automation import automation_since, run_expiry
from app.config import load_settings
from app.main import create_app
from app.orders import get_items, staff_cancel_order
from app.rule_chat import payment_text
from app.states import OrderStatus as S

from .conftest import new_bound_order
from .test_automation import later
from .test_bot import bot, feed, message_update, new_order  # noqa: F401
from .test_staff_and_web import _login

DOC_EVENT = {"amount": 1, "channel": "online | e-commerce", "currency": "EGP",
             "kashierOrderId": "9ad06b17-755b-4e21-9774-aff3e2726ac9", "merchantOrderId": "1653481557813", "method": "card",
             "orderReference": "TEST-ORD-38855", "status": "SUCCESS", "transactionId": "TX-249893963", "transactionResponseCode": "00"}
SENT = {"response": {"status": "SUCCESS", "operation": "initiate_r2p", "order": {"systemOrderId": "SYS-1"}}, "status": "SUCCESS"}


@pytest.fixture
def pay(settings):
    settings.kashier_mode, settings.kashier_mid, settings.kashier_api_key = "test", "MID-1-1", "test-key"
    settings.kashier_secret_key, settings.staff_chat_id = "test-secret", 999
    return settings


def fake(status=200, body=SENT, error=None, seen=None):
    def answer(request):
        if seen is not None:
            seen.append(request)
        if error:
            raise error
        return httpx.Response(status, json=body)
    return httpx.MockTransport(answer)


async def ask(db, settings, order, address="buyer@instapay", **kw):
    return await P.request_payment(db, settings, order["id"], address, transport=fake(**kw))


def event(reference, *, event="pay", key="test-key", **change):
    data = {**DOC_EVENT, "amount": 100, "method": "instapay", "merchantOrderId": reference, "transactionId": "TX-1", **change}
    data["signatureKeys"] = change.get("signatureKeys", sorted(DOC_EVENT))
    return json.dumps({"event": event, "data": data}).encode(), K.sign_event(data, key)


async def deliver(db, settings, notifier, reference, **kw):
    raw, signature = event(reference, **kw)
    result = P.receive_event(db, settings, raw, signature)
    await P.tell(db, settings, notifier, result)
    return result.outcome


def order_status(db, order):
    return db.one("SELECT status FROM orders WHERE id = ?", (order["id"],))["status"]


def request_row(db):
    return db.one("SELECT * FROM payment_requests ORDER BY id DESC LIMIT 1")


# --- signatures, against the worked examples in Kashier's documentation

def test_order_hash_matches_the_documented_example():
    assert K.order_hash("mid-0-1", "99", 20, "EGP", "11111") == "606a8a1307d64caf4e2e9bb724738f115a8972c27eccb2a8acd9194c357e4bec"


def test_event_signature_matches_the_documented_example():
    data = {**DOC_EVENT, "signatureKeys": list(reversed(DOC_EVENT))}
    assert K.sign_event(data, "11111") == "9610477b2255b2a8ef84fd89adfaa5f1305ff9c20324205851890f1ea03109f4"


def test_whole_amounts_are_signed_the_way_kashier_writes_them():
    data = {**DOC_EVENT, "signatureKeys": list(DOC_EVENT)}
    assert K.sign_event({**data, "amount": 1.0}, "11111") == K.sign_event(data, "11111")


# --- asking for the money

async def test_request_carries_the_deposit_and_does_not_confirm_anything(db, pay):
    order, seen = new_bound_order(db, pay), []
    assert (await ask(db, pay, order, seen=seen)).outcome == "sent"
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://test-fep.kashier.io/v3/orders"
    assert (body["apiOperation"], body["order"]["amount"], body["order"]["currency"]) == ("INITIATE_R2P", 100, "EGP")
    assert body["paymentMethod"]["instapay"]["payerAddress"] == "buyer@instapay"
    assert seen[0].headers["Kashier-Hash"] == K.order_hash("MID-1-1", body["order"]["reference"], 100, "EGP", "test-key")
    assert order_status(db, order) == S.AWAITING_PROOF and request_row(db)["status"] == "pending"


async def test_only_one_request_at_a_time(db, pay):
    order, seen = new_bound_order(db, pay), []
    await ask(db, pay, order, seen=seen)
    assert (await ask(db, pay, order, seen=seen)).outcome == "already_waiting"
    assert len(seen) == 1


@pytest.mark.parametrize("answer, expected", [
    ({"error": httpx.ReadTimeout("slow")}, "unknown"), ({"status": 502}, "unknown"), ({"body": {"what": 1}}, "unknown"),
    ({"error": httpx.ConnectError("down")}, "failed"),
    ({"status": 400, "body": {"response": {"status": "FAILURE", "transactionResponseCode": "20101"}}}, "failed")])
async def test_unclear_answers_are_never_retried_but_clear_failures_can_be(db, pay, answer, expected):
    order = new_bound_order(db, pay)
    assert (await ask(db, pay, order, **answer)).outcome == expected
    assert (await ask(db, pay, order)).outcome == ("already_waiting" if expected == "unknown" else "sent")


async def test_attempts_are_limited(db, pay):
    order = new_bound_order(db, pay)
    outcomes = [(await ask(db, pay, order, error=httpx.ConnectError("down"))).outcome for _ in range(6)]
    assert outcomes == ["failed"] * 5 + ["too_many"]


async def test_the_shops_own_address_is_refused(db, pay):
    order, seen = new_bound_order(db, pay), []
    assert (await ask(db, pay, order, address=pay.recipient_display.upper(), seen=seen)).outcome == "shop_address"
    assert seen == []


# --- Kashier reports the result

async def paid_order(db, pay):
    order = new_bound_order(db, pay)
    await ask(db, pay, order)
    return order, request_row(db)["reference"]


async def test_signed_payment_confirms_once(db, pay, notifier, sender):
    order, ref = await paid_order(db, pay)
    assert await deliver(db, pay, notifier, ref) == "confirmed"
    assert await deliver(db, pay, notifier, ref) == "duplicate"
    assert order_status(db, order) == S.CONFIRMED
    assert sum("تم تأكيد طلبك" in t for _, t in sender.sent) == 1


@pytest.mark.parametrize("bad", ["key", "amount", "missing", "unsigned_amount", "not_json"])
async def test_forged_or_altered_events_are_refused(db, pay, bad):
    order, ref = await paid_order(db, pay)
    raw, signature = event(ref, key="other" if bad == "key" else "test-key", **(
        {"signatureKeys": sorted(set(DOC_EVENT) - {"amount"})} if bad == "unsigned_amount" else {}))
    if bad == "amount":
        raw = raw.replace(b'"amount": 100', b'"amount": 999')
    if bad == "not_json":
        raw = b"[1]"
    with pytest.raises(P.BadSignature):
        P.receive_event(db, pay, raw, "" if bad == "missing" else signature)
    assert order_status(db, order) == S.AWAITING_PROOF


@pytest.mark.parametrize("change, outcome", [
    ({"event": "initiate_r2p"}, "ignored"), ({"status": "PENDING"}, "ignored"),
    ({"status": "FAILURE", "transactionResponseCode": "20201"}, "failed"),
    ({"amount": 99.99}, "needs_staff"), ({"currency": "USD"}, "needs_staff"), ({"transactionResponseCode": "20904"}, "needs_staff")])
async def test_anything_but_a_full_approved_payment_does_not_confirm(db, pay, notifier, change, outcome):
    order, ref = await paid_order(db, pay)
    assert await deliver(db, pay, notifier, ref, **change) == outcome
    assert order_status(db, order) == S.AWAITING_PROOF


async def test_unknown_reference_is_ignored(db, pay, notifier):
    order, ref = await paid_order(db, pay)
    assert await deliver(db, pay, notifier, ref + "0") == "ignored"


async def test_success_after_a_failure_still_counts_and_late_failure_does_not_undo(db, pay, notifier):
    order, ref = await paid_order(db, pay)
    await deliver(db, pay, notifier, ref, status="FAILURE", transactionResponseCode="20202", transactionId="TX-0")
    assert await deliver(db, pay, notifier, ref) == "confirmed"
    assert await deliver(db, pay, notifier, ref, status="FAILURE", transactionResponseCode="20202", transactionId="TX-0") == "ignored"
    assert order_status(db, order) == S.CONFIRMED and request_row(db)["status"] == "paid"


async def test_money_for_a_cancelled_order_goes_to_staff(db, pay, notifier, sender):
    order, ref = await paid_order(db, pay)
    await staff_cancel_order(db, notifier, order["id"], reason="", confirmed=True, staff="admin")
    assert await deliver(db, pay, notifier, ref) == "needs_staff"
    assert order_status(db, order) == S.CANCELLED
    assert any(chat == 999 and order["order_number"] in text for chat, text in sender.sent)


async def test_second_payment_goes_to_staff(db, pay, notifier, sender):
    order, ref = await paid_order(db, pay)
    await deliver(db, pay, notifier, ref)
    assert await deliver(db, pay, notifier, ref, transactionId="TX-2") == "needs_staff"
    assert any(chat == 999 for chat, _ in sender.sent)


async def test_refund_tells_staff_and_leaves_the_order(db, pay, notifier, sender):
    order, ref = await paid_order(db, pay)
    await deliver(db, pay, notifier, ref)
    assert await deliver(db, pay, notifier, ref, event="refund", transactionId="TX-R") == "needs_staff"
    assert order_status(db, order) == S.CONFIRMED


# --- a lost webhook

def listing(ref, **change):
    row = {"merchantOrderId": ref, "status": "CAPTURED", "totalCapturedAmount": 100, "order": {"currency": "EGP"}, "transactions": [
        {"operation": "initiate_r2p", "transactionId": "TX-0", "status": "SUCCESS", "amount": 100, "currency": "EGP"},
        {"operation": "pay", "transactionId": "TX-1", "status": "SUCCESS", "amount": 100, "currency": "EGP", "transactionResponseCode": "00"}]}
    return {"data": [{**row, "merchantOrderId": ref + "9"}, {**row, **change}]}


async def test_lost_webhook_is_found_by_asking(db, pay, notifier):
    order, ref = await paid_order(db, pay)
    seen = []
    await P.check_waiting(db, pay, notifier, now=later(minutes=5), transport=fake(body=listing(ref), seen=seen))
    assert order_status(db, order) == S.CONFIRMED
    assert seen[0].headers["Authorization"] == "test-secret"
    assert await deliver(db, pay, notifier, ref) == "duplicate"


@pytest.mark.parametrize("change", [{"status": "INITIATED"}, {"transactions": listing("x")["data"][1]["transactions"][:1]},
                                    {"merchantOrderId": "other"}])
async def test_asking_confirms_only_a_captured_payment_of_this_request(db, pay, notifier, change):
    order, ref = await paid_order(db, pay)
    await P.check_waiting(db, pay, notifier, now=later(minutes=5), transport=fake(body=listing(ref, **change)))
    assert order_status(db, order) == S.AWAITING_PROOF


async def test_no_answer_for_a_day_goes_to_staff_once(db, pay, notifier, sender):
    await paid_order(db, pay)
    for _ in range(2):
        await P.check_waiting(db, pay, notifier, now=later(hours=25), transport=fake(status=500))
    assert sum(chat == 999 for chat, _ in sender.sent) == 1


# --- the rest of the app knows money may be on its way

async def test_order_with_a_waiting_request_is_not_expired_or_changed_by_the_customer(db, pay, notifier):
    automation_since(db)
    order, ref = await paid_order(db, pay)
    assert (await run_expiry(db, pay, notifier, later(hours=25)))["cancelled"] == []
    tools = CustomerTools(db, pay, notifier, 111, 111)
    with pytest.raises(Exception, match="طلب دفع"):
        tools.prepare_cancel(order["order_number"])
    await deliver(db, pay, notifier, ref, status="FAILURE", transactionResponseCode="20202")
    assert tools.prepare_cancel(order["order_number"])


@pytest.mark.parametrize("text, address", [
    ("Buyer.1@InstaPay", "buyer.1@instapay"), ("عنواني buyer@instapay", "buyer@instapay"), ("me@gmail.com", None),
    ("حولت من buyer@instapay ومحدش رد", None), ("هو shop@instapay ده بتاعكم؟", None), ("فلوسي فين buyer@instapay", None)])
def test_address_is_taken_only_when_the_customer_gives_it(text, address):
    assert P.payer_address(text) == address


def test_texts_ask_for_the_address_only_when_kashier_is_on(db, settings, notifier):
    order = new_bound_order(db, settings)
    tools = CustomerTools(db, settings, notifier, 111, 111)
    assert "صورة التحويل" in payment_text(tools, order)
    settings.kashier_mode, settings.kashier_mid, settings.kashier_api_key = "test", "m", "k"
    assert "name@instapay" in payment_text(tools, order) and "صورة التحويل" not in payment_text(tools, order)


# --- web

def test_webhook_answers(db, pay):
    order = new_bound_order(db, pay)
    db_ref = "R-1"
    with db.transaction() as conn:
        conn.execute("INSERT INTO payment_requests(order_id, reference, amount_piastres, payer_address, status, created_at, updated_at) "
                     "VALUES (?,?,10000,'buyer@instapay','pending',?,?)", (order["id"], db_ref, order["created_at"], order["created_at"]))
    raw, signature = event(db_ref)
    with TestClient(create_app(pay, start_telegram=False)) as c:
        post = lambda sig, body=raw: c.post("/webhooks/kashier", content=body, headers={"x-kashier-signature": sig}).status_code
        assert post("bad") == 401
        assert post("ة".encode()) == 401
        assert post(signature, raw + b" " * 70_000) == 413
        assert (post(signature), post(signature)) == (200, 409)
        assert c.get("/demo/instapay").status_code == 404
    assert order_status(db, order) == S.CONFIRMED


def test_webhook_is_closed_when_kashier_is_off(settings):
    with TestClient(create_app(settings, start_telegram=False)) as c:
        assert c.post("/webhooks/kashier", content=b"{}").status_code == 404


@pytest.mark.parametrize("env", [{"KASHIER_MODE": "live"}, {"KASHIER_MODE": "nope"}, {"KASHIER_MODE": "test", "KASHIER_MID": "m"},
                                 {"KASHIER_MODE": "live", "KASHIER_MID": "m", "KASHIER_API_KEY": "k", "KASHIER_SECRET_KEY": "s"}])
def test_unsafe_setups_do_not_start(monkeypatch, env):  # the last one: live money in a demo shop
    for name in ("KASHIER_MODE", "KASHIER_MID", "KASHIER_API_KEY", "KASHIER_SECRET_KEY"):
        monkeypatch.setenv(name, env.get(name, ""))
    with pytest.raises(ValueError, match="KASHIER"):
        load_settings()


# --- the practice mode: same code, pretend InstaPay

async def test_practice_payment_goes_through_the_real_path(db, settings, notifier):
    settings.kashier_mode, settings.kashier_api_key = "simulation", "random"
    order = new_bound_order(db, settings)
    assert (await P.request_payment(db, settings, order["id"], "buyer@instapay")).outcome == "sent"
    with TestClient(create_app(settings, start_telegram=False)) as c:
        assert c.get("/demo/instapay", follow_redirects=False).status_code == 303
        csrf = _login(c)
        assert order["order_number"] in c.get("/demo/instapay").text
        c.post(f"/demo/instapay/{request_row(db)['id']}", data={"csrf": csrf, "answer": "approve"})
    assert order_status(db, order) == S.CONFIRMED


# --- the chat and the staff page

async def test_typing_the_address_in_the_chat_sends_the_request(bot, db, settings):
    settings.kashier_mode, settings.kashier_api_key = "simulation", "random"
    app, telegram = bot
    order = new_order(db, settings)
    await feed(app, message_update(500, text=f"/start {order['start_token']}"))
    assert "name@instapay" in telegram.sent[-1]["text"] and "صورة" not in telegram.sent[-1]["text"]
    await feed(app, message_update(500, text="buyer@instapay"))
    assert "طلب دفع بـ 100 ج.م" in telegram.sent[-1]["text"]
    assert request_row(db)["payer_address"] == "buyer@instapay"
    assert not db.all("SELECT 1 FROM chat_messages WHERE role = 'user' AND text LIKE '%buyer@%'")
    await feed(app, message_update(500, text="buyer@instapay"))
    assert "شغال بالفعل" in telegram.sent[-1]["text"]


async def test_staff_can_close_a_stuck_request_and_late_money_still_counts(db, pay, notifier):
    order, ref = await paid_order(db, pay)
    with TestClient(create_app(pay, start_telegram=False)) as c:
        csrf = _login(c)
        assert "buyer@instapay" in c.get(f"/admin/orders/{order['id']}").text
        c.post(f"/admin/payment-requests/{request_row(db)['id']}/close", data={"csrf": csrf, "checked": "yes"})
    assert request_row(db)["status"] == "failed"
    assert await deliver(db, pay, notifier, ref) == "confirmed"


async def test_closing_needs_the_checkbox(db, pay):
    await paid_order(db, pay)
    with TestClient(create_app(pay, start_telegram=False)) as c:
        c.post(f"/admin/payment-requests/{request_row(db)['id']}/close", data={"csrf": _login(c)})
    assert request_row(db)["status"] == "pending"


def test_welcome_speaks_about_the_request_and_not_about_the_shops_account(db, pay):
    order = new_bound_order(db, pay)
    text = M.welcome(order, get_items(db, order["id"]), pay)
    assert "ديمو بس" in text and "متحوّلش" not in text
    assert "(زي" not in text and "\u2066name@instapay\u2069" in text  # brackets beside Latin text come out reversed in Arabic


# --- the network fails just when the customer should hear the result

async def test_failed_result_message_is_sent_later_and_only_once(db, pay, notifier, sender):
    order, ref = await paid_order(db, pay)
    sender.fail = True
    assert await deliver(db, pay, notifier, ref) == "confirmed"
    sender.fail = False
    for _ in range(2):
        await notifier.resend_failed()
    assert sum("تم تأكيد طلبك" in t for _, t in sender.sent) == 1


async def test_resending_stops_after_a_few_tries_and_skips_old_messages(db, pay, notifier, sender):
    order, ref = await paid_order(db, pay)
    sender.fail = True
    await deliver(db, pay, notifier, ref)
    await notifier.resend_failed(now=later(hours=25))
    assert db.one("SELECT attempts FROM notifications")["attempts"] == 1
    for _ in range(9):
        await notifier.resend_failed()
    assert db.one("SELECT attempts FROM notifications")["attempts"] == 5
