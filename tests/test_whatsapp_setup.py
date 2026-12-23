"""The tool that saves the WhatsApp values, checks them at Meta and submits the texts. Nothing real."""
import os

import httpx
import pytest

from app import whatsapp_setup as W
from app.config import Settings
from app.whatsapp_chat import TEMPLATES

VALUES = {"WA_APP_ID": "5", "WA_APP_SECRET": "ab" * 16, "WA_TOKEN": "EAA" + "x" * 80, "WA_WABA_ID": "9", "WA_PHONE_NUMBER_ID": "111", "WA_NUMBER": "+20 100 000 0000"}


def ready(**changes):
    return Settings(**dict(wa_token="made-up-token", wa_app_id="5", wa_app_secret="s", wa_waba_id="9", wa_phone_number_id="111", wa_verify_token="word",
                           wa_number="201000000000", public_url="https://shop.example") | changes)


def meta(**changes):
    asked = []
    answers = {
        "/v27.0/111": {"status": "CONNECTED", "platform_type": "CLOUD_API", "name_status": "APPROVED", "health_status": {"can_send_message": "AVAILABLE"}},
        "/v27.0/9/phone_numbers": {"data": [{"id": "111"}]},
        "/v27.0/9/subscribed_apps": {"data": [{"whatsapp_business_api_data": {"id": "5"}}]},
        "/v27.0/5/subscriptions": {"data": [{"object": "whatsapp_business_account", "active": True, "fields": [{"name": "messages"}],
                                             "callback_url": "https://shop.example/whatsapp/webhook"}]},
        "/v27.0/9/message_templates": {"data": [{"name": n, "language": "ar", "status": "APPROVED", "category": "UTILITY"} for n in TEMPLATES]},
        "/whatsapp/webhook": W.PROBE} | {k.replace("__", "/"): v for k, v in changes.items()}

    def answer(request):
        asked.append(request)
        found = answers[request.url.path]
        return httpx.Response(200, text=found) if isinstance(found, str) else httpx.Response(400 if "error" in found else 200, json=found)
    return httpx.Client(transport=httpx.MockTransport(answer)), asked


def wrong(client, settings=None):
    return [name for name, ok, _ in W.check(settings or ready(), client) if not ok]


def test_everything_in_place():
    assert wrong(meta()[0]) == []


@pytest.mark.parametrize("path, answer, name", [
    ("__v27.0__9__subscribed_apps", {"data": []}, "التطبيق مشترك في الحساب"),
    ("__v27.0__5__subscriptions", {"data": []}, "عنوان الاستقبال متسجل"),
    ("__v27.0__9__phone_numbers", {"data": []}, "الرقم تبع الحساب"),
    ("__whatsapp__webhook", "<html>", "البرنامج بيرد على Meta"),
    ("__v27.0__9__message_templates", {"data": []}, "القوالب موافق عليها")])
def test_each_missing_step_is_named(path, answer, name):
    assert wrong(meta(**{path: answer})[0]) == [name]


def test_metas_reason_is_shown_and_the_rest_still_runs():
    client, _ = meta(**{"__v27.0__111": {"error": {"code": 190, "message": "expired"}}})
    results = W.check(ready(), client)
    assert len(results) == 7 and any(not ok and "190" in note for _, ok, note in results)


def test_missing_values_are_named_without_asking_meta():
    client, asked = meta()
    (_, ok, note), = W.check(ready(wa_token=""), client)
    assert not ok and note == "WA_TOKEN" and not asked


def test_saving_keeps_the_rest_of_the_file_and_leaves_whatsapp_off(tmp_path):
    env = tmp_path / ".env"
    env.write_text("PORT=8001\nWA_TOKEN=old\n# note\n", encoding="utf-8")
    W.save(env, VALUES)
    text = env.read_text(encoding="utf-8")
    assert "PORT=8001" in text and "# note" in text and "old" not in text and "WHATSAPP=" not in text
    assert oct(os.stat(env).st_mode)[-3:] == "600"
    word = next(line for line in text.splitlines() if line.startswith("WA_VERIFY_TOKEN="))
    W.save(env, VALUES)
    assert len(word) > 40 and word in env.read_text(encoding="utf-8")  # Meta has it by now, so it must not change


@pytest.mark.parametrize("name, value", [("WA_TOKEN", ""), ("WA_TOKEN", "short"), ("WA_APP_SECRET", "not hex"), ("WA_PHONE_NUMBER_ID", "+20 100"),
                                         ("WA_NUMBER", "0109"), ("WA_TOKEN", "EAA" + "x" * 80 + "\nPORT=1")])
def test_a_wrong_value_saves_nothing(tmp_path, name, value):
    with pytest.raises(W.Refused) as problem:
        W.save(tmp_path / ".env", VALUES | {name: value})
    assert not (tmp_path / ".env").exists() and (not value or value not in str(problem.value))


def test_only_missing_texts_are_submitted():
    client, asked = meta(**{"__v27.0__9__message_templates": {"id": "1", "status": "PENDING", "data": [{"name": "order_confirmed", "language": "ar", "status": "APPROVED"}]}})
    done = W.submit_templates(ready(), client)
    posts = [r for r in asked if r.method == "POST"]
    assert len(posts) == len(done) == len(TEMPLATES) - 1
    import json
    for request in posts:
        body = json.loads(request.content)
        part, = body["components"]
        assert body["category"] == "utility" and body["language"] == "ar" and body["name"] != "order_confirmed"
        assert len(part["example"]["body_text"][0]) == part["text"].count("{{")
