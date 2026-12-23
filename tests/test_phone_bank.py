"""Bank messages sent by an Android phone in the shop straight to the server."""
import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app
from app.states import OrderStatus as S

from .test_bank_inbox import sms
from .test_settlement import auto, send_screenshot, status  # noqa: F401

KEY = "k" * 40


@pytest.fixture
def phone(auto):  # noqa: F811
    auto.bank_phone_key, auto.bank_sms_sender = KEY, "Banque Misr"
    app = create_app(auto, start_telegram=False)

    def send(text, sender="Banque Misr", key=KEY, signature=None, stamp=None):
        raw = json.dumps({"from": sender, "text": text, "sentStamp": stamp, "receivedStamp": stamp, "sim": "1"}, ensure_ascii=False).encode()
        signature = hmac.new(key.encode(), raw, hashlib.sha256).hexdigest() if signature is None else signature
        return client.post("/phone/bank-sms", content=raw, headers={"X-Signature": signature.encode("latin-1")})

    with TestClient(app) as client:
        send.client = client
        yield send


def transfers(db):
    return db.one("SELECT COUNT(*) AS n FROM received_transfers")["n"]


async def test_bank_message_confirms_the_order(db, auto, notifier, phone):  # noqa: F811
    order = await send_screenshot(db, auto, notifier)
    assert phone(sms()).json() == {"result": "recorded"}
    assert status(db, order) == S.CONFIRMED


def test_a_resent_message_counts_once(db, phone):
    text = sms()
    assert phone(text).json() == {"result": "recorded"}
    again = phone(text)
    assert (again.status_code, again.json()) == (200, {"result": "already_recorded"})
    assert transfers(db) == 1


@pytest.mark.parametrize("bad", [{"key": "x" * 40}, {"signature": ""}, {"signature": "é"}])
def test_only_our_phone_is_heard(db, phone, bad):
    assert phone(sms(), **bad).status_code == 401
    assert transfers(db) == 0


@pytest.mark.parametrize("sender", ["+201000000000", "", "Banque Misr\nx"])
def test_other_senders_change_nothing(db, phone, sender):
    answer = phone(sms(), sender=sender)
    assert (answer.status_code, answer.json()) == (200, {"result": "ignored"})  # 200: the phone must not send it again
    assert transfers(db) == 0


def test_other_accounts_and_other_texts_change_nothing(db, auto, phone):  # noqa: F811
    assert phone("كود التحقق 123456").json() == {"result": "ignored"}
    auto.bank_sms_account = "9999"
    assert phone(sms()).json() == {"result": "ignored"}
    assert transfers(db) == 0


@pytest.mark.parametrize("raw", [b"[]", b"{", b'{"from": 1, "text": "x"}', b"\xff"])
def test_broken_signed_bodies_are_refused(db, phone, raw):
    signature = hmac.new(KEY.encode(), raw, hashlib.sha256).hexdigest()
    assert phone.client.post("/phone/bank-sms", content=raw, headers={"X-Signature": signature}).status_code == 400


def test_too_long_is_refused(phone):
    assert phone("x" * 20_000).status_code == 413


def test_off_without_a_key(auto, phone):  # noqa: F811
    auto.bank_phone_key = ""
    assert phone(sms(), key="").status_code == 404


GOOD = {"PUBLIC_URL": "https://shop.example.com/", "ADMIN_PASSWORD": "a-long-password", "SESSION_SECRET": "s" * 32,
        "BANK_PHONE_KEY": KEY, "BANK_SMS_SENDER": "Banque Misr"}


@pytest.fixture
def env(monkeypatch):
    def use(**changes):
        for name, value in {"KASHIER_MODE": "", **GOOD, **changes}.items():
            monkeypatch.setenv(name, value)
        return load_settings("luna-boutique")
    return use


def test_links_use_the_public_address(env):
    assert env().base_url == "https://shop.example.com"
    assert env(PUBLIC_URL="", HOST="127.0.0.1", PORT="8000").base_url == "http://127.0.0.1:8000"


@pytest.mark.parametrize("change", [{"PUBLIC_URL": "http://shop.example.com"}, {"ADMIN_PASSWORD": "short"},
                                    {"SESSION_SECRET": ""}, {"BANK_PHONE_KEY": "short"}, {"BANK_SMS_SENDER": ""}])
def test_unsafe_public_settings_do_not_start(env, change):
    with pytest.raises(ValueError):
        env(**change)


def test_login_cookie_is_https_only_on_a_public_address(auto):  # noqa: F811
    auto.public_url = "https://testserver"
    with TestClient(create_app(auto, start_telegram=False), base_url="https://testserver") as client:
        assert "secure" in client.get("/admin/login").headers["set-cookie"].lower()


def from_iphone(phone, text, key=KEY, sender="Banque Misr"):
    """An iPhone shortcut cannot sign. It sends the key itself, over https."""
    return phone.client.post("/phone/bank-sms", json={"from": sender, "text": text}, headers={"X-Phone-Key": key})


async def test_an_iphone_shortcut_confirms_the_order(db, auto, notifier, phone):  # noqa: F811
    order = await send_screenshot(db, auto, notifier)
    assert from_iphone(phone, sms()).json() == {"result": "recorded"}
    assert status(db, order) == S.CONFIRMED


@pytest.mark.parametrize("key", ["", "x" * 40, KEY[:-1], KEY + "k"])
def test_an_iphone_with_a_wrong_key_is_not_heard(db, phone, key):
    assert from_iphone(phone, sms(), key=key).status_code == 401
    assert transfers(db) == 0


def test_an_iphone_message_is_stamped_on_arrival(db, phone, monkeypatch):
    seen = []
    monkeypatch.setattr("app.phone_bank.read_message", lambda sender, text, settings, arrived: seen.append(arrived) or {
        "reference": "123456789012", "amount_piastres": 500, "received_at": arrived.isoformat()})
    from_iphone(phone, sms())
    from app.db import utcnow
    assert abs((utcnow() - seen[0]).total_seconds()) < 5


def test_the_check_address_says_whether_the_key_is_right(db, phone):
    """The shortcut's owner opens it once, so a typing mistake shows before a customer pays."""
    assert phone.client.get("/phone/check", headers={"X-Phone-Key": KEY}).json() == {"result": "ok"}
    assert phone.client.get("/phone/check", headers={"X-Phone-Key": "x"}).status_code == 401
    assert transfers(db) == 0
