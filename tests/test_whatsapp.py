"""Customers on WhatsApp, against a pretend Meta. No network, made-up people."""
import hashlib
import hmac
import json
import logging
import time
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from app import messages_ar as M
from app import orders as O
from app.automation import run_reminders
from app.config import Settings, load_settings
from app.db import FIRST_WHATSAPP_ID, now_iso, on_whatsapp
from app.main import create_app, secret_filters
from app.notifier import BothSenders, UnavailableSender
from app.settlement import settle
from app.states import OrderStatus as S
from app.whatsapp_chat import TEMPLATES, WhatsAppLine, shape  # whatsapp.py has its own tests

from .conftest import make_png
from .test_matching import auto  # noqa: F401
from .test_proofs import matching
from .test_settlement import RealReader, status
from .test_split_payments import pay

SECRET, LINK = "made-up-app-secret", "https://ipn.eg/C/Q/demo/instapay?x=1"


class Meta:
    """Answers like the Graph API and remembers what it was asked."""

    def __init__(self):
        self.sent, self.seen, self.uploads, self.errors, self.image = [], [], 0, [], make_png()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        assert request.headers["Authorization"] == "Bearer made-up-token"
        if path.endswith("/111/messages"):
            body = json.loads(request.content)
            if body.get("status") == "read":
                self.seen.append(body["message_id"])
                return httpx.Response(200, json={"success": True})
            if self.errors:
                code = self.errors.pop(0)
                if isinstance(code, Exception):
                    raise code
                return httpx.Response(400, json={"error": {"code": code, "message": "no"}})
            self.sent.append(body)
            return httpx.Response(200, json={"messages": [{"id": f"wamid.out{len(self.sent)}"}]})
        if path.endswith("/111/media"):
            self.uploads += 1
            return httpx.Response(200, json={"id": "qr-1"})
        if path.endswith("/photo-1"):
            return httpx.Response(200, json={"url": "https://media.example/photo", "mime_type": "image/png", "file_size": len(self.image)})
        if path == "/photo":
            return httpx.Response(200, content=self.image)
        return httpx.Response(404, json={"error": {"code": 100, "message": "unknown"}})

    def words(self, kind=None):
        return [json.dumps(b, ensure_ascii=False) for b in self.sent if kind in (None, b["type"])]


class Shop:
    def __init__(self, client, meta, db, settings):
        self.client, self.meta, self.db, self.settings, self.n = client, meta, db, settings, 0
        self.notifier = client.app.state.deps.notifier

    def hook(self, user="EG.77", secret=SECRET, id=None, number="111", contact=None, wait=True, **message):
        self.n += 1
        value = {"metadata": {"phone_number_id": number}, "contacts": [{"user_id": user, "profile": {"name": "t"}} | (contact or {})],
                 "messages": [{"id": id or f"in{self.n}", "timestamp": str(int(time.time())), "from_user_id": user, **message}]}
        return self.post(value, secret, wait)

    def post(self, value, secret=SECRET, wait=True):
        raw = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": value}]}]}).encode()
        answer = self.client.post("/whatsapp/webhook", content=raw, headers={
            "X-Hub-Signature-256": "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()})
        if wait:
            self.settled()
        return answer

    def settled(self):
        for _ in range(300):
            if not self.client.app.state.whatsapp.busy:
                return
            time.sleep(0.01)
        raise AssertionError("still working")

    def text(self, body, **kw):
        return self.hook(type="text", text={"body": body}, **kw)

    def photo(self, **kw):
        return self.hook(type="image", image={"id": "photo-1", "mime_type": "image/png"}, **kw)

    def tap(self, id, **kw):
        return self.hook(type="interactive", interactive={"type": "button_reply", "button_reply": {"id": id, "title": "x"}}, **kw)

    def order(self, open_chat=True, user="EG.77"):
        order = O.create_order(self.db, self.settings, "عميل تجريبي", "01012345678", "عنوان تجريبي للاختبار، القاهرة", {"SM-OUD-100": 1})
        if open_chat:
            self.text(f"طلب\n{order['start_token']}", user=user)
        return order

    def run(self, work, *args):
        return self.client.portal.call(work, *args)

    def day_later(self):
        with self.db.transaction() as conn:
            conn.execute("UPDATE wa_people SET last_in = last_in - 90000")

    def note(self, kind):
        return self.db.one("SELECT * FROM notifications WHERE kind = ? ORDER BY id DESC LIMIT 1", (kind,))


@pytest.fixture
def ready(auto):  # noqa: F811
    for name, value in dict(whatsapp_on=True, wa_token="made-up-token", wa_app_secret=SECRET, wa_phone_number_id="111",
                            wa_verify_token="word", wa_number="201000000000").items():
        setattr(auto, name, value)
    return auto


@pytest.fixture
def shop(db, ready, monkeypatch):
    monkeypatch.setattr(WhatsAppLine, "waits", (0, 0))
    meta = Meta()
    app = create_app(ready, start_telegram=False, whatsapp_transport=httpx.MockTransport(meta))
    app.state.deps.analyzer = RealReader(matching(ref="700000000001"))
    with TestClient(app) as client:
        yield Shop(client, meta, db, ready)


# --- the door

def test_off_means_closed(db, auto):  # noqa: F811
    app = create_app(auto, start_telegram=False)
    with TestClient(app) as client:
        assert client.get("/whatsapp/webhook").status_code == client.post("/whatsapp/webhook", content=b"{}").status_code == 404
        assert isinstance(app.state.deps.notifier.sender, UnavailableSender)


def test_meta_can_check_the_address(shop):
    ask = {"hub.mode": "subscribe", "hub.verify_token": "word", "hub.challenge": "12345"}
    answer = shop.client.get("/whatsapp/webhook", params=ask)
    assert (answer.status_code, answer.text) == (200, "12345")
    assert shop.client.get("/whatsapp/webhook", params=ask | {"hub.verify_token": "guess"}).status_code == 403


def test_a_forged_message_is_refused(shop):
    assert shop.text("x", secret="guess").status_code == 401
    assert not shop.meta.sent and not shop.db.all("SELECT * FROM wa_inbox")


def test_a_huge_or_broken_body_is_refused(shop):
    assert shop.client.post("/whatsapp/webhook", content=b"x" * (4 * 1024 * 1024)).status_code == 413
    sign = "sha256=" + hmac.new(SECRET.encode(), b"{", hashlib.sha256).hexdigest()
    assert shop.client.post("/whatsapp/webhook", content=b"{", headers={"X-Hub-Signature-256": sign}).status_code == 400


def test_messages_for_another_number_are_not_ours(shop):
    assert shop.text("x", number="222").status_code == 200
    assert not shop.meta.sent


# --- the journey

def test_from_the_order_page_to_confirmed(shop, db, ready):
    order = shop.order()
    assert status(db, order["id"]) == S.AWAITING_PROOF
    shop.photo()
    pay(db, 100, "700000000001")
    shop.run(settle, db, ready, shop.notifier)
    assert status(db, order["id"]) == S.CONFIRMED
    assert "تم تأكيد طلبك" in shop.meta.words()[-1]
    assert all(b["recipient"] == "EG.77" and "to" not in b for b in shop.meta.sent)  # the number is hidden
    assert {n["status"] for n in db.all("SELECT status FROM notifications")} == {"sent"}


def test_a_known_phone_is_used(shop):
    shop.text("السلام عليكم", contact={"wa_id": "201000000001"}, **{"from": "201000000001"})
    assert shop.meta.sent[0]["to"] == "201000000001"


def test_the_same_message_twice_is_answered_once(shop):
    for _ in range(3):
        shop.text("السلام عليكم", id="same")
    assert len(shop.meta.sent) == 1


def test_somebody_else_cannot_take_the_order(shop, db):
    order = shop.order()
    shop.text(order["start_token"], user="EG.88")
    assert "حساب واتساب تاني" in shop.meta.words()[-1]
    assert len(db.all("SELECT * FROM telegram_bindings")) == 1


def test_a_code_that_does_not_exist(shop):
    shop.text("كود الطلب: " + "x" * 32)
    assert "مش صالح" in shop.meta.words()[-1]


def test_opening_the_link_again_shows_the_order(shop):
    order = shop.order()
    shop.text(order["start_token"])
    assert "مربوط بحسابك بالفعل" in shop.meta.words()[-1]


def test_taps_and_typed_words(shop):
    order = shop.order()
    shop.tap(f"status:{order['id']}")
    assert "مستنيين صورة تحويل العربون" in shop.meta.words()[-1]
    shop.tap("orders")
    first = shop.meta.sent[-1]["interactive"]
    shop.text("طلباتي")
    assert shop.meta.sent[-1]["interactive"] == first
    assert first["type"] == "list" and order["order_number"] in first["action"]["sections"][0]["rows"][0]["title"]


def test_a_file_that_is_not_a_picture(shop):
    shop.order()
    shop.hook(type="audio", audio={"id": "a", "mime_type": "audio/ogg"})
    assert "مش مدعوم" in shop.meta.words()[-1]


def test_a_reaction_needs_no_answer(shop):
    shop.hook(type="reaction", reaction={"message_id": "x", "emoji": "👍"})
    assert not shop.meta.sent


def test_a_picture_that_is_too_big(shop):
    shop.order()
    shop.settings.max_upload_bytes = 10
    shop.photo()
    assert "مش مدعوم" in shop.meta.words()[-1]


# --- people

def test_a_new_number_keeps_the_order(shop, db):
    order = shop.order()
    shop.hook(type="system", system={"type": "user_changed_user_id", "user_id": "EG.99", "previous_user_id": "EG.77"})
    shop.photo(user="EG.99")
    assert db.one("SELECT COUNT(*) AS n FROM payment_proofs WHERE order_id = ?", (order["id"],))["n"] == 1


def test_a_new_number_that_wrote_first_still_gets_the_order(shop, db):
    order = shop.order()
    shop.text("السلام عليكم", user="EG.99")
    shop.hook(user="EG.99", type="system", system={"type": "user_changed_user_id", "user_id": "EG.99", "previous_user_id": "EG.77"})
    shop.photo(user="EG.99")
    assert db.one("SELECT COUNT(*) AS n FROM payment_proofs WHERE order_id = ?", (order["id"],))["n"] == 1


def test_two_people_without_an_id_are_two_people(shop, db):
    for phone in ("201000000001", "201000000002"):
        shop.text("هاي", user="", contact={"wa_id": phone}, **{"from": phone})
    shop.text("هاي", user="EG.5", contact={"wa_id": "201000000001"}, **{"from": "201000000001"})
    people = db.all("SELECT * FROM wa_people ORDER BY id")
    assert [p["user_id"] for p in people] == ["EG.5", "phone:201000000002"]
    assert all(on_whatsapp(p["id"]) for p in people) and not on_whatsapp(8_000_000_000) and not on_whatsapp(-1001234567890)


# --- when things break

def test_a_crash_after_answering_meta_loses_nothing(db, ready, shop):
    event = {"kind": "message", "key": "message:lost", "id": "lost", "phone_number_id": "111", "user_id": "EG.77", "type": "text", "text": "السلام عليكم"}
    shop.text("هاي")
    with db.transaction() as conn:
        person = conn.execute("SELECT id FROM wa_people").fetchone()["id"]
        conn.execute("INSERT INTO wa_inbox(key, person, event, created_at) VALUES ('message:lost', ?, ?, ?)", (person, json.dumps(event), now_iso()))
    meta = Meta()
    with TestClient(create_app(ready, start_telegram=False, whatsapp_transport=httpx.MockTransport(meta))) as client:
        Shop(client, meta, db, ready).settled()
    assert meta.seen == ["lost"] and len(meta.sent) == 1


def test_a_picture_that_cannot_be_fetched_is_tried_again_then_the_customer_is_asked(shop, db):
    shop.order()
    before = len(shop.meta.sent)
    shop.hook(type="image", image={"id": "gone", "mime_type": "image/png"})
    assert len(shop.meta.sent) == before
    for _ in range(3):
        shop.run(shop.client.app.state.whatsapp.wake)
        shop.settled()
    assert len(shop.meta.sent) == before + 1 and "مش قادرين نفتح الصورة" in shop.meta.words()[-1]
    assert not db.all("SELECT * FROM wa_inbox WHERE done_at IS NULL")


def test_what_people_wrote_is_not_kept_in_the_inbox(shop, db):
    shop.text("كلام خاص")
    assert [r["event"] for r in db.all("SELECT event FROM wa_inbox")] == [""]


def test_a_busy_moment_at_meta_is_waited_out(shop):
    shop.meta.errors = [131056, 131000]
    shop.text("السلام عليكم")
    assert len(shop.meta.sent) == 1


def test_a_refused_message_is_not_repeated_blindly(shop):
    shop.meta.errors = [131026, 999]
    shop.text("السلام عليكم")
    assert not shop.meta.sent and shop.meta.errors == [999]


def test_a_failure_that_meta_reports_later_is_recorded(shop, db):
    shop.order()
    sent = shop.note("welcome")
    assert sent["status"] == "sent" and sent["telegram_message_id"] == "wamid.out1"
    shop.post({"metadata": {"phone_number_id": "111"}, "statuses": [
        {"id": "wamid.out1", "status": "failed", "timestamp": "1", "errors": [{"code": 131026}]}]})
    assert shop.note("welcome")["status"] == "failed" and "131026" in shop.note("welcome")["last_error"]


# --- 24 hours

def test_a_confirmation_after_a_day_uses_the_approved_text(shop, db, ready):
    order = shop.order()
    shop.photo()
    shop.day_later()
    pay(db, 100, "700000000001")
    shop.run(settle, db, ready, shop.notifier)
    body = shop.meta.sent[-1]
    assert body["type"] == "template" and body["template"]["name"] == "order_confirmed"
    values = [p["text"] for p in body["template"]["components"][0]["parameters"]]
    assert values[0] == order["order_number"] and "2,350" in values[1]
    assert shop.note("order_confirmed")["status"] == "sent"


def test_without_an_approved_text_it_is_marked_failed(shop, db):
    order = shop.order()
    shop.day_later()
    person = db.one("SELECT id FROM wa_people")["id"]
    before = len(shop.meta.sent)
    outcome = shop.run(lambda: shop.notifier.notify(order["id"], person, "under_review", "x"))
    assert outcome.status == "failed" and len(shop.meta.sent) == before


@pytest.mark.parametrize("kind, name", [("order_confirmed", "order_confirmed"), ("proof_reminder", "deposit_reminder"), ("part_payment", "deposit_part"),
                                        ("replacement_requested", "new_picture_needed"), ("proof_rejected", "new_picture_needed"),
                                        ("order_cancelled", "order_cancelled"), ("order_expired", "order_cancelled")])
def test_every_late_message_fits_its_text(shop, db, kind, name):
    order = shop.order()
    shop.day_later()
    person = db.one("SELECT id FROM wa_people")["id"]
    assert shop.run(lambda: shop.notifier.notify(order["id"], person, kind, "x")).status == "sent"
    body = shop.meta.sent[-1]["template"]
    assert body["name"] == name and body["language"]["code"] == "ar"
    assert len(body["components"][0]["parameters"]) == TEMPLATES[name].count("{{")


def test_templates_follow_metas_rules():
    for text in TEMPLATES.values():
        assert not text.startswith("{{") and not text.rstrip(".").endswith("}}")


# --- shapes

def test_the_pay_button_is_one_message_with_a_link(shop, monkeypatch):
    object.__setattr__(shop.settings.shop, "pay_link", LINK)
    try:
        shop.order()
    finally:
        object.__setattr__(shop.settings.shop, "pay_link", "")
    action = shop.meta.sent[0]["interactive"]
    assert action["type"] == "cta_url" and action["action"]["parameters"] == {"display_text": M.BUTTON_PAY, "url": LINK}


def test_the_qr_is_uploaded_once(shop, tmp_path):
    picture = tmp_path / "qr.png"
    picture.write_bytes(make_png())
    object.__setattr__(shop.settings.shop, "pay_qr", picture)
    try:
        shop.order()
        shop.order(user="EG.88")
    finally:
        object.__setattr__(shop.settings.shop, "pay_qr", None)
    images = [b for b in shop.meta.sent if b["type"] == "image"]
    assert [i["image"]["id"] for i in images] == ["qr-1", "qr-1"] and shop.meta.uploads == 1
    assert "*" in images[0]["image"]["caption"] and "<b>" not in images[0]["image"]["caption"]


def test_a_long_text_still_goes_out():
    from app.bot import main_keyboard
    long = "س" * 5000
    assert shape(long, main_keyboard(1))["type"] == "text" and len(shape(long)["text"]["body"]) == 4096
    with_link = shape("س" * 1500, main_keyboard(1, LINK))["text"]["body"]
    assert with_link.endswith(LINK)
    assert shape(long, main_keyboard(1, LINK))["text"]["body"].endswith(LINK)


# --- pages, reminders, both channels together

def test_the_order_page_opens_whatsapp_with_the_code(shop):
    order = shop.order(open_chat=False)
    page = shop.client.get(f"/order/{order['view_token']}").text
    assert "https://wa.me/201000000000?text=" in page and order["start_token"] in page and "تيليجرام" not in page


def test_while_testing_customers_still_get_telegram(shop):
    shop.settings.whatsapp_test = True
    shop.client.app.state.bot_username = "SomeBot"
    order = shop.order(open_chat=False)
    page = f"/order/{order['view_token']}"
    assert "wa.me" not in shop.client.get(page).text and "wa.me" in shop.client.get(page + "?whatsapp").text
    assert "تيليجرام" in shop.client.get("/").text


def test_an_order_already_on_telegram_stays_there(shop, db):
    order = shop.order(open_chat=False)
    shop.client.app.state.bot_username = "SomeBot"
    O.bind_order(db, order["start_token"], 500, 500, None)
    page = shop.client.get(f"/order/{order['view_token']}").text
    assert "t.me/SomeBot" in page and "wa.me" not in page


def test_reminders_reach_whatsapp_without_telegram(shop, db, ready):
    order = shop.order()
    with db.transaction() as conn:
        conn.execute("INSERT OR REPLACE INTO demo_settings VALUES ('automation_since', '2000-01-01T00:00:00+00:00')")
    from app.db import utcnow
    shop.run(run_reminders, db, ready, shop.notifier, utcnow() + timedelta(hours=1))
    assert shop.note("proof_reminder")["status"] == "sent" and order["order_number"] in shop.meta.words()[-1]


async def test_staff_stay_on_telegram():
    class Keep:
        def __init__(self): self.got = []
        async def send(self, chat_id, text, reply_markup=None):
            self.got.append(chat_id)
            return 1
    telegram, whatsapp = Keep(), Keep()
    both = BothSenders(telegram, whatsapp)
    for chat in (555, -100123, FIRST_WHATSAPP_ID, FIRST_WHATSAPP_ID + 9):
        await both.send(chat, "x")
    assert telegram.got == [555, -100123] and whatsapp.got == [FIRST_WHATSAPP_ID, FIRST_WHATSAPP_ID + 9]


# --- settings

GOOD = {"WHATSAPP": "on", "WA_TOKEN": "t" * 60, "WA_APP_SECRET": "a" * 32, "WA_PHONE_NUMBER_ID": "111", "WA_VERIFY_TOKEN": "v" * 20,
        "WA_NUMBER": "+20 100 000 0000", "PUBLIC_URL": "https://shop.example", "ADMIN_PASSWORD": "p" * 12, "SESSION_SECRET": "s" * 32}


def test_settings(monkeypatch):
    for name, value in GOOD.items():
        monkeypatch.setenv(name, value)
    s = load_settings()
    assert s.whatsapp_on and s.wa_number == "201000000000"
    assert not s.whatsapp_test
    monkeypatch.setenv("WHATSAPP", "test")
    assert load_settings().whatsapp_on and load_settings().whatsapp_test
    monkeypatch.setenv("WHATSAPP", "")
    assert not load_settings().whatsapp_on
    monkeypatch.setenv("WHATSAPP", "soon")
    with pytest.raises(ValueError, match="WHATSAPP"):
        load_settings()


@pytest.mark.parametrize("missing", ["WA_TOKEN", "WA_APP_SECRET", "WA_PHONE_NUMBER_ID", "WA_VERIFY_TOKEN", "WA_NUMBER", "PUBLIC_URL"])
def test_half_a_setup_says_what_is_missing(monkeypatch, missing):
    for name, value in GOOD.items():
        monkeypatch.setenv(name, "" if name == missing else value)
    with pytest.raises(ValueError, match=missing) as problem:
        load_settings()
    assert GOOD["WA_TOKEN"] not in str(problem.value)


def test_our_word_for_meta_stays_out_of_the_log():
    line = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s "GET %s"', ("1.2.3.4", "/whatsapp/webhook?hub.verify_token=secret-word"), None)
    assert all(f.filter(line) for f in secret_filters(Settings(wa_verify_token="secret-word")))
    assert "secret-word" not in line.getMessage() and "/whatsapp/webhook" in line.getMessage()
