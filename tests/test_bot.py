"""Bot handler tests against a fake Telegram transport. No network, no real bot."""

from __future__ import annotations

import itertools
import json

import pytest
from telegram import Update
from telegram.request import BaseRequest

from app.analysis.simulation import SCENARIO_SETTING_KEY, SimulationAnalyzer
from app.bot import BotDeps, build_application
from app.notifier import Notifier, TelegramSender
from app.orders import create_order
from app.states import OrderStatus as S

from .conftest import make_png


class FakeTelegram(BaseRequest):
    def __init__(self, image: bytes = b""):
        self.image = image
        self.sent: list[dict] = []
        self._ids = itertools.count(100)

    @property
    def read_timeout(self):
        return 5

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, request_data=None, read_timeout=None, write_timeout=None,
                         connect_timeout=None, pool_timeout=None):
        if "/file/bot" in url:
            return 200, self.image
        params = request_data.parameters if request_data else {}
        endpoint = url.rsplit("/", 1)[-1]
        if endpoint == "getMe":
            result = {"id": 1, "is_bot": True, "first_name": "Demo", "username": "ScentMaisonDemoBot"}
        elif endpoint == "sendMessage":
            self.sent.append(params)
            result = {"message_id": next(self._ids), "date": 0, "chat": {"id": params["chat_id"], "type": "private"},
                      "text": params["text"]}
        elif endpoint == "getFile":
            result = {"file_id": params["file_id"], "file_unique_id": "u", "file_size": len(self.image),
                      "file_path": "photos/file.png"}
        elif endpoint in ("answerCallbackQuery", "sendChatAction"):
            result = True
        else:
            raise AssertionError(f"unexpected Telegram call {endpoint}")
        return 200, json.dumps({"ok": True, "result": result}).encode()


@pytest.fixture
async def bot(db, settings):
    settings.telegram_bot_token = "123456:TEST-TOKEN-not-real"
    fake = FakeTelegram(make_png())
    notifier = Notifier(db, None)
    app = build_application(settings, BotDeps(db, settings, SimulationAnalyzer(db), notifier), request=fake)
    notifier.sender = TelegramSender(app.bot)
    await app.initialize()
    yield app, fake
    await app.shutdown()


_update_ids = itertools.count(1)


def _user(uid):
    return {"id": uid, "is_bot": False, "first_name": f"User{uid}"}


def message_update(uid, *, text=None, photo=False, document_mime=None, update_id=None):
    msg = {"message_id": 1, "date": 0, "chat": {"id": uid, "type": "private"}, "from": _user(uid)}
    if text is not None:
        msg["text"] = text
        if text.startswith("/"):
            msg["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
    if photo:
        msg["photo"] = [{"file_id": "small", "file_unique_id": "s", "width": 8, "height": 8, "file_size": 100},
                        {"file_id": "large", "file_unique_id": "l", "width": 64, "height": 64, "file_size": 2000}]
    if document_mime:
        msg["document"] = {"file_id": "doc", "file_unique_id": "d", "mime_type": document_mime, "file_name": "x"}
    return {"update_id": update_id or next(_update_ids), "message": msg}


def callback_update(uid, data):
    return {"update_id": next(_update_ids), "callback_query": {
        "id": "cb1", "from": _user(uid), "chat_instance": "ci", "data": data,
        "message": {"message_id": 5, "date": 0, "chat": {"id": uid, "type": "private"}, "text": "x"}}}


async def feed(app, data):
    await app.process_update(Update.de_json(data, app.bot))


def new_order(db, settings):
    return create_order(db, settings, "سارة أحمد", "01012345678", "١٥ شارع تجريبي، القاهرة", {"SM-OUD-100": 1})


async def test_start_binds_and_sends_deposit_instructions(bot, db, settings):
    app, fake = bot
    order = new_order(db, settings)
    await feed(app, message_update(500, text=f"/start {order['start_token']}"))
    text = fake.sent[-1]["text"]
    assert order["order_number"] in text and "100 ج.م" in text
    assert settings.recipient_display in text and "ديمو بس" in text
    assert db.one("SELECT status FROM orders WHERE id = ?", (order["id"],))["status"] == S.AWAITING_PROOF


async def test_duplicate_update_is_processed_once(bot, db, settings):
    app, fake = bot
    order = new_order(db, settings)
    data = message_update(500, text=f"/start {order['start_token']}", update_id=987654)
    await feed(app, data)
    await feed(app, data)
    assert len(fake.sent) == 1


async def test_second_user_cannot_claim(bot, db, settings):
    app, fake = bot
    order = new_order(db, settings)
    await feed(app, message_update(500, text=f"/start {order['start_token']}"))
    await feed(app, message_update(600, text=f"/start {order['start_token']}"))
    assert "حساب تيليجرام تاني" in fake.sent[-1]["text"]
    assert db.one("SELECT telegram_user_id FROM telegram_bindings")["telegram_user_id"] == 500


async def test_photo_creates_proof_and_goes_to_review(bot, db, settings):
    app, fake = bot
    db.set_setting(SCENARIO_SETTING_KEY, "matching")
    order = new_order(db, settings)
    await feed(app, message_update(500, text=f"/start {order['start_token']}"))
    await feed(app, message_update(500, photo=True))
    texts = [m["text"] for m in fake.sent]
    assert any("استلمنا الصورة" in t for t in texts)
    assert db.one("SELECT status FROM orders WHERE id = ?", (order["id"],))["status"] == S.NEEDS_REVIEW
    assert db.one("SELECT COUNT(*) n FROM payment_proofs")["n"] == 1


async def test_image_document_is_accepted_and_pdf_is_refused(bot, db, settings):
    app, fake = bot
    db.set_setting(SCENARIO_SETTING_KEY, "matching")
    order = new_order(db, settings)
    await feed(app, message_update(500, text=f"/start {order['start_token']}"))
    await feed(app, message_update(500, document_mime="application/pdf"))
    assert "مش مدعوم" in fake.sent[-1]["text"]
    assert db.one("SELECT COUNT(*) n FROM payment_proofs")["n"] == 0
    await feed(app, message_update(500, document_mime="image/png"))
    assert db.one("SELECT COUNT(*) n FROM payment_proofs")["n"] == 1


async def test_multiple_orders_require_explicit_selection(bot, db, settings):
    app, fake = bot
    db.set_setting(SCENARIO_SETTING_KEY, "matching")
    a, b = new_order(db, settings), new_order(db, settings)
    await feed(app, message_update(500, text=f"/start {a['start_token']}"))
    await feed(app, message_update(500, text=f"/start {b['start_token']}"))  # b is now the active order
    await feed(app, message_update(500, photo=True))                      # goes to b, named explicitly
    assert b["order_number"] in [m["text"] for m in fake.sent if "استلمنا" in m["text"]][-1]
    assert db.one("SELECT status FROM orders WHERE id = ?", (b["id"],))["status"] == S.NEEDS_REVIEW

    # b is under review and a is waiting: a new photo must NOT be attached silently.
    fake.image = make_png()
    await feed(app, message_update(500, photo=True))
    assert "اختار" in fake.sent[-1]["text"] and "reply_markup" in fake.sent[-1]
    assert db.one("SELECT COUNT(*) n FROM payment_proofs WHERE order_id = ?", (a["id"],))["n"] == 0

    await feed(app, callback_update(500, f"select:{a['id']}"))
    assert a["order_number"] in fake.sent[-1]["text"]
    await feed(app, message_update(500, photo=True))
    assert db.one("SELECT COUNT(*) n FROM payment_proofs WHERE order_id = ?", (a["id"],))["n"] == 1


async def test_other_user_cannot_select_foreign_order(bot, db, settings):
    app, fake = bot
    order = new_order(db, settings)
    await feed(app, message_update(500, text=f"/start {order['start_token']}"))
    await feed(app, callback_update(600, f"select:{order['id']}"))
    await feed(app, callback_update(600, f"status:{order['id']}"))
    assert all(order["order_number"] not in m["text"] for m in fake.sent if m["chat_id"] == 600)


async def test_an_expired_customer_is_told_to_send_the_photo_here_and_it_reopens_the_order(bot, db, settings, notifier, sender):
    from app.automation import automation_since, run_expiry

    from .test_automation import later
    app, fake = bot
    db.set_setting(SCENARIO_SETTING_KEY, "matching")
    automation_since(db)
    order = new_order(db, settings)
    await feed(app, message_update(500, text=f"/start {order['start_token']}"))
    await run_expiry(db, settings, notifier, later(hours=25))
    assert "ابعت" in sender.sent[-1][1] and "هنا" in sender.sent[-1][1]
    await feed(app, message_update(500, photo=True))
    assert db.one("SELECT status FROM orders WHERE id = ?", (order["id"],))["status"] == S.NEEDS_REVIEW
