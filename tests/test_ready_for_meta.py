"""What was still missing before a real shop goes on the internet and on WhatsApp."""

from __future__ import annotations

import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from app import whatsapp_setup as W
from app.config import Settings
from app.main import create_app
from app.security import OrderGuard
from tools import server


# --- Meta wants an address with a privacy policy before an app can be published

def test_the_privacy_page_is_open_and_names_the_shop(settings):
    with TestClient(create_app(settings, start_telegram=False)) as web:
        page = web.get("/privacy")
        assert page.status_code == 200 and settings.shop.name in page.text
        assert "WhatsApp" in page.text and "InstaPay" in page.text
        assert 'href="/privacy"' in web.get("/").text


# --- the steps at Meta that had no command

def ready(**changes):
    return Settings(**dict(wa_token="made-up-token", wa_app_id="5", wa_app_secret="s", wa_waba_id="9", wa_phone_number_id="111", wa_verify_token="word",
                           wa_number="201000000000", public_url="https://shop.example") | changes)


def meta(status="CONNECTED", fail=None):
    asked = []

    def answer(request):
        asked.append(request)
        if fail and fail in request.url.path and request.method == "POST":
            return httpx.Response(400, json={"error": {"code": 2200, "message": "callback verification failed"}})
        if request.url.path == "/whatsapp/webhook":
            return httpx.Response(200, text=W.PROBE)
        return httpx.Response(200, json={"status": status, "success": True})
    return httpx.Client(transport=httpx.MockTransport(answer)), asked


def posts(asked):
    return [(r.url.path, dict(httpx.QueryParams(r.content.decode())) if b"=" in r.content else json.loads(r.content or b"{}"), r.headers["authorization"])
            for r in asked if r.method == "POST"]


def test_connect_joins_the_account_and_gives_meta_our_address():
    client, asked = meta()
    W.connect(ready(), client)
    (joined, _, token), (told, body, app_token) = posts(asked)
    assert joined == "/v27.0/9/subscribed_apps" and token == "Bearer made-up-token"
    assert told == "/v27.0/5/subscriptions" and app_token == "Bearer 5|s"
    assert body == {"object": "whatsapp_business_account", "callback_url": "https://shop.example/whatsapp/webhook", "verify_token": "word", "fields": "messages"}


def test_connect_registers_a_number_that_is_not_connected_yet():
    client, asked = meta(status="PENDING")
    W.connect(ready(), client, ask_pin=lambda: "123456")
    assert posts(asked)[0][:2] == ("/v27.0/111/register", {"messaging_product": "whatsapp", "pin": "123456"})


@pytest.mark.parametrize("pin", ["", "12345", "abcdef"])
def test_a_wrong_pin_sends_nothing(pin):
    client, asked = meta(status="PENDING")
    with pytest.raises(W.Refused):
        W.connect(ready(), client, ask_pin=lambda: pin)
    assert not posts(asked)


def test_connect_shows_metas_reason_without_our_secrets():
    client, _ = meta(fail="subscriptions")
    with pytest.raises(W.Refused) as problem:
        W.connect(ready(), client)
    assert "2200" in str(problem.value) and "word" not in str(problem.value)


def test_connect_stops_while_the_shop_does_not_answer():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404 if "webhook" in r.url.path else 200, json={"status": "CONNECTED"})))
    with pytest.raises(W.Refused):
        W.connect(ready(), client)


# --- new settings reach the server without copying lines by hand

class Pretend:
    def __init__(self):
        self.done = []

    def run(self, command, send=None, keep=False):
        self.done.append((command, send))
        return b""


def test_settings_are_replaced_and_the_shop_starts_again(tmp_path, monkeypatch):
    home = tmp_path / "clients" / "one"
    home.mkdir(parents=True)
    (home / ".env").write_text("WA_TOKEN=t\nPORT=8000\nBANK_PHONE_KEY=" + "k" * 48 + "\n", encoding="utf-8")
    monkeypatch.setattr(server, "ROOT", tmp_path)
    there = Pretend()
    server.send_settings(there, "one", "shop.example.com")
    (write, sent), (start, _) = there.done
    assert "clients/one/.env" in write and b"WA_TOKEN=t" in sent and b"PORT" not in sent
    assert start == "bash deploy/on-server.sh start one shop.example.com"


def test_a_started_shop_always_reads_its_settings_again():
    script = (server.ROOT / "deploy" / "on-server.sh").read_text()
    assert re.search(r"compose up -d --force-recreate", script)  # a replaced .env stays invisible to a container that keeps running


# --- the internet can reach the order page

def test_one_visitor_cannot_flood_the_shop_with_orders():
    guard = OrderGuard(most=3, seconds=60)
    assert [guard.too_many("a", t) for t in (0, 1, 2, 3)] == [False, False, False, True]
    assert guard.too_many("b", 3) is False and guard.too_many("a", 62.5) is False


def order(web, n, address="1.2.3.4"):
    page = web.get("/").text
    sku = re.search(r'name="qty_([^"]+)"', page)[1]
    return web.post("/checkout", data={"name": "عميل للاختبار", "phone": "01012345678", "address": f"شارع الاختبار رقم {n}، القاهرة", f"qty_{sku}": "1"},
                    headers={"X-Forwarded-For": address}, follow_redirects=False).status_code


def test_the_order_page_counts_visitors_by_their_own_address(settings):
    settings.public_url = "https://testserver"
    with TestClient(create_app(settings, start_telegram=False), base_url="https://testserver") as web:
        web.app.state.order_guard = OrderGuard(most=2, seconds=60)
        assert [order(web, n) for n in range(3)] == [303, 303, 429]
        assert order(web, 9, "5.6.7.8") == 303


@pytest.mark.parametrize("path", ["", "/seed", "/reset", "/fixtures", "/scenario"])
def test_the_practice_panel_does_not_exist_in_a_real_shop(settings, path):
    from dataclasses import replace
    settings.shop, settings.analysis_mode, settings.admin_password = replace(settings.shop, demo=False), "local", "a-long-password"
    with TestClient(create_app(settings, start_telegram=False)) as web:
        csrf = re.search(r'name="csrf" value="([^"]+)"', web.get("/admin/login").text)[1]
        assert web.post("/admin/login", data={"password": "a-long-password", "csrf": csrf}, follow_redirects=False).status_code == 303
        csrf = re.search(r'name="csrf" value="([^"]+)"', web.get("/admin").text)[1]
        answer = web.post("/admin/demo" + path, data={"csrf": csrf, "confirm_text": "RESET", "scenario": "x"}) if path else web.get("/admin/demo")
        assert answer.status_code == 404


def test_whatsapp_is_switched_without_editing_the_file(tmp_path):
    env = tmp_path / ".env"
    env.write_text("PORT=8001\nWHATSAPP=off\n", encoding="utf-8")
    with pytest.raises(W.Refused):
        W.switch(env, "test")  # nothing saved yet: the shop would refuse to start
    W.save(env, {"WA_APP_ID": "5", "WA_APP_SECRET": "ab" * 16, "WA_TOKEN": "E" * 80, "WA_WABA_ID": "9", "WA_PHONE_NUMBER_ID": "1", "WA_NUMBER": "+201000000000"})
    W.switch(env, "test")
    assert env.read_text(encoding="utf-8").count("WHATSAPP=") == 1 and "WHATSAPP='test'" in env.read_text(encoding="utf-8")
    W.switch(env, "off")
    assert "WHATSAPP='off'" in env.read_text(encoding="utf-8") and "PORT=8001" in env.read_text(encoding="utf-8")
