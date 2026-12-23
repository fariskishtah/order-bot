"""Shapes and limits of WhatsApp messages (made-up ids and numbers only)."""
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import pytest

from app import whatsapp as W

SECRET = "made-up-secret"


def hook(messages=(), statuses=(), contacts=(), phone_id="111"):
    value = {"messaging_product": "whatsapp", "metadata": {"display_phone_number": "201000000000", "phone_number_id": phone_id}}
    if messages:
        value |= {"messages": list(messages), "contacts": list(contacts)}
    if statuses:
        value["statuses"] = list(statuses)
    return {"object": "whatsapp_business_account", "entry": [{"id": "9", "changes": [{"field": "messages", "value": value}]}]}


def text(body="hi", id="wamid.1", **who):
    return {"id": id, "timestamp": "1797900000", "type": "text", "text": {"body": body}, **(who or {"from": "201000000001", "from_user_id": "EG.1"})}


def sign(raw):
    return "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()


# --- is it really Meta?

def test_signature_covers_the_exact_bytes():
    raw = '{"a": "\\u0637\\u0644\\u0628"}'.encode()
    assert W.from_meta(raw, sign(raw), SECRET)
    assert not W.from_meta(json.dumps(json.loads(raw), ensure_ascii=False).encode(), sign(raw), SECRET)


@pytest.mark.parametrize("header", [None, "", "sha256=", "sha256=abc", "طلب", "md5=1"])
def test_missing_or_broken_signature_is_refused(header):
    assert not W.from_meta(b"{}", header, SECRET)


def test_an_empty_secret_never_lets_anything_in():
    forged = "sha256=" + hmac.new(b"", b"{}", hashlib.sha256).hexdigest()
    assert not W.from_meta(b"{}", forged, "")


def test_the_first_check_returns_the_bare_challenge():
    asked = {"hub.mode": "subscribe", "hub.verify_token": "word", "hub.challenge": "12345"}
    assert W.challenge(asked, "word") == "12345"
    assert W.challenge(asked, "other") is None
    assert W.challenge({**asked, "hub.verify_token": ""}, "") is None


# --- reading

def test_every_message_of_every_entry_is_read():
    first, second = hook([text("a", "1"), text("b", "2")]), hook([text("c", "3")], phone_id="222")
    events = W.read({"object": "whatsapp_business_account", "entry": first["entry"] + second["entry"]})
    assert [(e.text, e.phone_number_id) for e in events] == [("a", "111"), ("b", "111"), ("c", "222")]


def test_a_customer_with_a_hidden_number():
    event, = W.read(hook([text(from_user_id="EG.7")], contacts=[{"user_id": "EG.7", "profile": {"name": "Test"}}]))
    assert (event.user_id, event.phone, event.name) == ("EG.7", "", "Test")
    assert W.address(event.user_id, event.phone) == {"recipient": "EG.7"}


def test_a_known_number_goes_in_to():
    assert W.address("EG.7", "201000000001") == {"to": "201000000001"}
    with pytest.raises(ValueError):
        W.address("", "")


def test_a_user_id_is_never_taken_for_a_phone():
    with pytest.raises(ValueError):
        W.address("", "EG.7")


@pytest.mark.parametrize("body, button", [
    ({"type": "interactive", "interactive": {"type": "button_reply", "button_reply": {"id": "status:5", "title": "x"}}}, "status:5"),
    ({"type": "interactive", "interactive": {"type": "list_reply", "list_reply": {"id": "select:8", "title": "x"}}}, "select:8"),
    ({"type": "button", "button": {"payload": "pay:3", "text": "x"}}, "pay:3"),
])
def test_every_kind_of_tap(body, button):
    message = {k: v for k, v in text().items() if k != "text"} | body
    assert W.read(hook([message]))[0].button == button


def test_a_photo_and_a_photo_sent_as_a_file():
    base = {k: v for k, v in text().items() if k not in ("text", "type")}
    photo, file = W.read(hook([
        base | {"id": "1", "type": "image", "image": {"id": "m1", "mime_type": "image/jpeg", "caption": "paid"}},
        base | {"id": "2", "type": "document", "document": {"id": "m2", "mime_type": "image/png", "filename": "a.png"}}]))
    assert (photo.media_id, photo.mime, photo.text) == ("m1", "image/jpeg", "paid")
    assert (file.media_id, file.mime) == ("m2", "image/png")


def test_a_shared_phone_number_is_only_trusted_from_the_button():
    def shared(origin):
        message = {"id": "1", "timestamp": "1797900000", "type": "contacts", "from_user_id": "EG.7",
                   "contacts": [{"origin": origin, "phones": [{"phone": "+20 100 000 0001", "wa_id": "201000000001"}]}]}
        return W.read(hook([message]))[0].shared_phone
    assert shared("contact_request") == "201000000001"
    assert shared("other") == ""


def test_a_failed_delivery_says_why():
    event, = W.read(hook(statuses=[{"id": "wamid.9", "status": "failed", "timestamp": "1797900000", "recipient_id": "201000000001",
                                    "errors": [{"code": 131047, "title": "Re-engagement message"}]}]))
    assert (event.kind, event.status, event.error) == ("status", "failed", 131047)


def test_the_same_message_has_one_key_and_each_status_its_own():
    assert W.read(hook([text(id="1")]))[0].key == W.read(hook([text(id="1")]))[0].key
    keys = {W.read(hook(statuses=[{"id": "1", "status": s, "timestamp": "1"}]))[0].key for s in ("sent", "delivered", "read")}
    assert len(keys) == 3


@pytest.mark.parametrize("payload", [{}, {"object": "page", "entry": []}, {"object": "whatsapp_business_account"}, [], None,
                                     {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "account_update", "value": {}}]}]}])
def test_other_events_are_ignored_quietly(payload):
    assert W.read(payload) == []


def test_an_unknown_kind_of_message_still_arrives():
    message = {k: v for k, v in text().items() if k != "text"} | {"type": "sticker", "sticker": {"id": "m"}}
    assert W.read(hook([message]))[0].type == "sticker"


def test_status_never_goes_back():
    assert W.further("read", "delivered") == "read"
    assert W.further("sent", "delivered") == "delivered"
    assert W.further("failed", "sent") == "failed"
    assert W.further(None, "sent") == "sent"


# --- the 24 hours

def test_free_text_only_within_24_hours():
    now = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
    assert W.can_write_freely(now - timedelta(hours=23), now)
    assert not W.can_write_freely(now - timedelta(hours=24), now)
    assert not W.can_write_freely(None, now)


# --- writing

def test_telegram_html_becomes_whatsapp_text():
    assert W.plain("طلب <b>PT-1</b>: <code>name@instapay</code> &amp; <i>شكرًا</i>") == "طلب *PT-1*: name@instapay & _شكرًا_"


def test_bold_survives_spaces_and_lines():
    assert W.plain("<b> مهم </b>بعده") == " *مهم* بعده"
    assert W.plain("<b>سطر\nتاني</b>") == "*سطر*\n*تاني*"


def test_buttons():
    body = W.buttons("اختار", [("yes:1", "أيوه"), ("no:1", "لأ")])
    assert body["interactive"]["action"]["buttons"][0] == {"type": "reply", "reply": {"id": "yes:1", "title": "أيوه"}}
    json.dumps(body)


@pytest.mark.parametrize("make", [
    lambda: W.buttons("x", []),
    lambda: W.buttons("x", [(str(i), str(i)) for i in range(4)]),
    lambda: W.buttons("x", [("1", "💳 افتح إنستا باي وحوّل")]),
    lambda: W.buttons("x", [("1", "نفسه"), ("2", "نفسه")]),
    lambda: W.buttons("x" * 1025, [("1", "a")]),
    lambda: W.buttons("", [("1", "a")]),
    lambda: W.menu("x", "اختار", [(str(i), str(i), "") for i in range(11)]),
    lambda: W.menu("x", "اختار", [("1", "t" * 25, "")]),
    lambda: W.link_button("x", "t" * 21, "https://example.com"),
    lambda: W.text("x" * 4097),
])
def test_what_meta_would_refuse_is_refused_here_first(make):
    with pytest.raises(ValueError):
        make()


def test_a_menu_has_a_section_title():
    section, = W.menu("x", "اختار", [("1", "طلب", "")])["interactive"]["action"]["sections"]
    assert section["title"] and section["rows"] == [{"id": "1", "title": "طلب"}]


def test_template_parameters_follow_their_order():
    body = W.template("deposit_reminder", "ar", ["PT-1", "100"])
    assert [p["text"] for p in body["template"]["components"][0]["parameters"]] == ["PT-1", "100"]
    assert "components" not in W.template("hello", "ar")["template"]
    with pytest.raises(ValueError):
        W.template("deposit_reminder", "ar", ["سطر\nتاني"])


def test_order_link_opens_the_chat_with_the_words_ready():
    assert W.chat_link("+20 100 000 0000", "طلب abc_-") == "https://wa.me/201000000000?text=%D8%B7%D9%84%D8%A8%20abc_-"


def test_a_customer_who_changed_number_can_be_joined_to_the_old_one():
    message = {"from": "201000000001", "id": "1", "timestamp": "1", "type": "system",
               "system": {"type": "user_changed_number", "wa_id": "201000000002", "user_id": "EG.8", "previous_user_id": "EG.7"}}
    event, = W.read(hook([message]))
    assert (event.user_id, event.phone, event.previous_user_id) == ("EG.8", "201000000002", "EG.7")
