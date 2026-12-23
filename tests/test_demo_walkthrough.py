import io
import json
import re
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import web
from app.analysis.base import Extraction
from app.analysis.local_ocr import extract_fields, read_images
from app.demo import demo_receipt
from app.main import create_app
from app.rules import FAIL, RuleContext, check_date
from app.settlement import parse_bank_sms


@pytest.fixture
def page(settings):
    s = replace(settings, analysis_mode="local", auto_confirm=True, n8n_webhook_key="hook-key")
    with TestClient(create_app(s, start_telegram=False)) as c:
        login = c.get("/admin/login").text
        c.post("/admin/login", data={"password": "test-password", "csrf": re.search(r'name="csrf" value="([^"]+)"', login)[1]})
        c.csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/admin/demo").text)[1]
        yield c


def n8n(monkeypatch, handler):
    monkeypatch.setattr(web, "n8n_transport", httpx.MockTransport(handler))


@pytest.mark.skipif(sys.platform != "darwin", reason="the free reader is part of macOS")
def test_the_bots_own_reader_reads_the_receipt(settings, tmp_path):
    for kind, amount, recipient in (("good", 100, settings.shop.accounts[0]), ("low", 50, settings.shop.accounts[0]), ("other", 100, "perfume.outlet.eg@instapay")):
        image, receipt = demo_receipt(settings, kind)
        sent_as_file, sent_as_photo = tmp_path / f"{kind}.png", tmp_path / f"{kind}.jpg"
        sent_as_file.write_bytes(image)
        small = Image.open(io.BytesIO(image)).convert("RGB")
        small.thumbnail((1280, 1280))  # what Telegram does to a photo
        small.save(sent_as_photo, quality=82)
        for read in read_images([sent_as_file, sent_as_photo]):
            got = extract_fields(read["lines"])
            assert (got.amount_egp, got.recipient, got.transaction_reference, got.transfer_status) == (amount, recipient, receipt["reference"], "success")
            assert got.transfer_datetime[:16] == receipt["at"][:16]


def test_the_bank_message_matches_the_receipt(settings):
    _, receipt = demo_receipt(settings, "good")
    sms = parse_bank_sms(receipt["sms"])
    assert (sms["amount_piastres"], sms["reference"]) == (10000, receipt["reference"])


def test_receipt_downloads_as_a_picture(page):
    r = page.post("/admin/demo/receipt", data={"csrf": page.csrf, "kind": "good"})
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert Image.open(io.BytesIO(r.content)).format == "PNG"
    assert page.post("/admin/demo/receipt", data={"csrf": page.csrf, "kind": "x"}).status_code == 404


def test_money_goes_through_n8n(page, monkeypatch):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"result": "confirmed", "confirmed_orders": ["SM-1001"]})
    n8n(monkeypatch, handler)
    assert "اعمل إيصال الأول" in page.post("/admin/demo/money", data={"csrf": page.csrf}).text
    page.post("/admin/demo/receipt", data={"csrf": page.csrf, "kind": "good"})
    assert "SM-1001" in page.post("/admin/demo/money", data={"csrf": page.csrf}).text
    assert len(seen) == 1 and seen[0].headers["X-Webhook-Key"] == "hook-key"
    assert parse_bank_sms(json.loads(seen[0].content)["text"])["amount_piastres"] == 10000


def test_n8n_being_off_is_said_plainly(page, monkeypatch):
    def handler(request):
        raise httpx.ConnectError("off")
    n8n(monkeypatch, handler)
    page.post("/admin/demo/receipt", data={"csrf": page.csrf, "kind": "good"})
    assert "n8n مش شغال" in page.post("/admin/demo/money", data={"csrf": page.csrf}).text


def test_a_real_shop_has_no_such_buttons(settings):
    s = replace(settings, analysis_mode="local", shop=replace(settings.shop, demo=False))
    with TestClient(create_app(s, start_telegram=False)) as c:
        token = re.search(r'name="csrf" value="([^"]+)"', c.get("/admin/login").text)[1]
        c.post("/admin/login", data={"password": "test-password", "csrf": token})
        assert c.get("/admin/demo").status_code == 404
        token = re.search(r'name="csrf" value="([^"]+)"', c.get("/admin").text)[1]
        assert c.post("/admin/demo/receipt", data={"csrf": token, "kind": "good"}).status_code == 404
        assert c.post("/admin/demo/money", data={"csrf": token}).status_code == 404


def test_buttons_need_the_password(settings):
    with TestClient(create_app(settings, start_telegram=False)) as c:
        assert c.post("/admin/demo/money", data={"csrf": "x"}, follow_redirects=False).status_code in (303, 401, 403)


@pytest.mark.skipif(sys.platform != "darwin", reason="the free reader is part of macOS")
def test_every_receipt_still_says_demo_across_its_values(settings, tmp_path):
    """It looks like the real app's screen, so the mark must be on the values, not only at an edge someone can crop."""
    image, _ = demo_receipt(settings, "good")
    picture = Image.open(io.BytesIO(image)).convert("RGB")
    w, h = picture.size
    file = tmp_path / "middle.png"
    picture.crop((0, h // 3, w, h * 5 // 6)).save(file)
    middle = picture.crop((0, h // 3, w, h * 5 // 6))
    reddish = sum(r > 225 and g < 226 and b < 226 and r - g > 18 and abs(g - b) < 14 for r, g, b in middle.get_flattened_data())
    assert reddish > middle.width * middle.height * 0.02


@pytest.mark.skipif(sys.platform != "darwin", reason="the free reader is part of macOS")
def test_the_old_receipt_is_two_days_old_at_ten_and_its_date_is_read(settings, tmp_path):
    image, receipt = demo_receipt(settings, "old")
    at = datetime.fromisoformat(receipt["at"])
    assert (at.hour, at.minute) == (10, 0) and (datetime.now(at.tzinfo).date() - at.date()).days == 2
    file = tmp_path / "old.png"
    file.write_bytes(image)
    got = extract_fields(read_images([file])[0]["lines"])
    assert (got.amount_egp, got.recipient, got.transfer_datetime[:16]) == (100, settings.shop.accounts[0], receipt["at"][:16])


def test_the_old_receipt_is_refused_as_older_than_the_order(settings):
    _, receipt = demo_receipt(settings, "old")
    now = datetime.now(timezone.utc)
    ctx = RuleContext(1, now, settings.shop.deposit_piastres, settings.shop.accounts, timedelta(minutes=10), "x", now)
    assert check_date(Extraction(transfer_datetime=receipt["at"]), ctx).outcome == FAIL
