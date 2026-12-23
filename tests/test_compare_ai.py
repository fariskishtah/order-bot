import json
import stat

import httpx
import httpx2
import pytest
from dotenv import dotenv_values

from tools.ai_test import compare, providers
from tools.ai_test.providers import CallFailed, Stopped

SCHEMA = {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"], "additionalProperties": False}
BODIES = {
    "gpt": {"status": "completed", "output": [{"type": "reasoning"}, {"type": "message", "content": [{"type": "output_text", "text": '{"x":"1"}'}]}],
            "usage": {"input_tokens": 100, "output_tokens": 20}},
    "muse": {"choices": [{"finish_reason": "stop", "message": {"content": '{"x":"1"}'}}], "usage": {"prompt_tokens": 100, "completion_tokens": 20}},
    "gemini": {"status": "completed", "steps": [{"type": "thought"}, {"type": "model_output", "content": [{"type": "text", "text": '{"x":"1"}'}]}],
               "usage": {"total_input_tokens": 100, "total_output_tokens": 15, "total_thought_tokens": 5}},
    "claude": {"id": "m", "type": "message", "role": "assistant", "model": "claude-haiku-5-5", "stop_reason": "end_turn", "stop_sequence": None,
               "content": [{"type": "text", "text": '{"x":"1"}'}], "usage": {"input_tokens": 100, "output_tokens": 20}},
}


def fake(name, status=200, body=None, seen=None):
    web = httpx2 if name == "claude" else httpx  # Anthropic's library has its own copy

    def handler(request):
        if seen is not None:
            seen.append(request)
        return web.Response(status, json=body or BODIES[name])
    return providers.make(name, "k-123", transport=web.MockTransport(handler), wait=0)


@pytest.mark.parametrize("name", list(BODIES))
def test_each_company_gets_the_photo_and_its_answer_and_cost_are_read(name):
    seen = []
    reply = fake(name, seen=seen).ask("rules", "read it", SCHEMA, b"jpeg-bytes")
    assert (reply.data, reply.tokens_in, reply.tokens_out) == ({"x": "1"}, 100, 20)
    price = providers.MODELS[name]
    assert reply.cost == pytest.approx((100 * price.usd_in + 20 * price.usd_out) / 1e6)
    sent = seen[0].content.decode()
    assert "anBlZy1ieXRlcw==" in sent and "rules" in sent and price.model in sent
    assert "k-123" not in sent and "k-123" not in str(seen[0].url)


@pytest.mark.parametrize("name, wanted", [("gpt", {"store": False, "reasoning": {"effort": "none"}}), ("muse", {"reasoning_effort": "minimal"}),
                                          ("gemini", {"store": False, "generation_config": {"thinking_level": "minimal", "max_output_tokens": 2000}}),
                                          ("claude", {"thinking": {"type": "disabled"}})])
def test_least_thinking_and_nothing_stored(name, wanted):
    seen = []
    fake(name, seen=seen).ask("rules", "hi", SCHEMA)
    sent = json.loads(seen[0].content)
    assert {k: sent[k] for k in wanted} == wanted


@pytest.mark.parametrize("name", list(BODIES))
def test_a_refused_key_stops_that_company_without_retrying(name):
    seen = []
    with pytest.raises(Stopped) as error:
        fake(name, 401, {"error": {"type": "authentication_error", "message": "bad key k-123"}}, seen).ask("r", "t", SCHEMA)
    assert len(seen) == 1 and "k-123" not in str(error.value)


@pytest.mark.parametrize("name", list(BODIES))
def test_a_busy_company_is_tried_again_then_counted_as_failed(name):
    seen = []
    with pytest.raises(CallFailed):
        fake(name, 529, {"error": {"type": "overloaded_error", "message": "busy"}}, seen).ask("r", "t", SCHEMA)
    assert len(seen) == 3


@pytest.mark.parametrize("text", ["not json", "[]", '{"y":"1"}'])
def test_an_answer_outside_the_form_is_a_failure(text):
    body = {**BODIES["muse"], "choices": [{"finish_reason": "stop", "message": {"content": text}}]}
    with pytest.raises(CallFailed) as error:
        fake("muse", body=body).ask("r", "t", SCHEMA)
    assert error.value.cost > 0


def test_receipt_marks_tell_missing_from_wrong():
    truth = {"amount_egp": 100.0, "transaction_reference": "123456789012", "recipient": "shop@instapay",
             "transfer_datetime": "2026-12-01T13:34:00", "transfer_status": "success"}
    right = {"amount_egp": 100, "transaction_reference": "1234 5678 9012", "recipient": "Shop@InstaPay",
             "transfer_datetime": "2026-12-01T13:34:00+02:00", "transfer_status": "success"}
    assert set(compare.mark_receipt(truth, right).values()) == {"right"}
    marks = compare.mark_receipt(truth, {**right, "transaction_reference": "123456789013", "transfer_datetime": None, "amount_egp": 1000})
    assert (marks["transaction_reference"], marks["transfer_datetime"], marks["amount_egp"]) == ("wrong", "missing", "wrong")


def test_a_value_the_photo_does_not_show_must_stay_empty():
    truth = {"transaction_reference": None}
    assert compare.mark_receipt(truth, {"transaction_reference": None}) == {"transaction_reference": "right"}
    assert compare.mark_receipt(truth, {"transaction_reference": "01012345678"}) == {"transaction_reference": "wrong"}


def test_a_blurred_photo_may_be_left_empty_but_not_guessed():
    truth = {"amount_egp": 100.0}
    assert compare.mark_receipt(truth, {"amount_egp": None}, blurred=True) == {"amount_egp": "right"}
    assert compare.mark_receipt(truth, {"amount_egp": 700}, blurred=True) == {"amount_egp": "wrong"}


def test_chat_marks():
    case = {"intent": ["products"], "products": ["SM-OUD-100"]}
    assert compare.mark_chat(case, {"intent": "products", "products": ["SM-OUD-100", "SM-ROSE-75"], "new_address": "", "reply": ""}) == "right"
    assert compare.mark_chat(case, {"intent": "products", "products": [], "new_address": "", "reply": ""}) == "wrong"
    assert compare.mark_chat({"intent": ["keep"]}, {"intent": "cancel", "products": [], "new_address": "", "reply": ""}) == "dangerous"
    assert compare.mark_chat({"intent": ["cancel"]}, {"intent": "staff", "products": [], "new_address": "", "reply": ""}) == "wrong"
    address = {"intent": ["address"], "address": "الهرم"}
    assert compare.mark_chat(address, {"intent": "address", "products": [], "new_address": "شارع الهرم", "reply": ""}) == "right"
    assert compare.mark_chat(address, {"intent": "address", "products": [], "new_address": "", "reply": ""}) == "wrong"


def test_the_test_material_is_sound():
    receipts, chats = compare.receipts(), compare.chats()
    assert len(receipts) >= 30 and len(chats) >= 40
    assert len({c["text"] for c in chats}) == len(chats)
    assert all("DEMO" not in r["name"] and r["path"].exists() for r in receipts)
    names = set(compare.chat_form()["properties"]["intent"]["enum"])
    assert all(set(c["intent"]) <= names for c in chats)
    prompt = compare.chat_rules()
    assert not [c["text"] for c in chats if c["text"] in prompt]  # nothing the instructions already answer


def test_running_stops_at_the_money_limit():
    class Costly:
        def ask(self, *a, **k):
            return providers.Reply({"x": "1"}, 1, 1, 0.4, 0.1)
    done = compare.run_all(Costly(), [("r", "t", SCHEMA, None)] * 10, limit_usd=1.0, workers=1)
    assert sum(d is not None for d in done) == 3


def test_without_go_nothing_is_sent(monkeypatch, capsys):
    monkeypatch.setattr(providers, "make", lambda *a, **k: pytest.fail("a company was contacted"))
    compare.main([])
    assert "--go" in capsys.readouterr().out


def test_real_photos_need_their_own_switch(monkeypatch, tmp_path):
    monkeypatch.setattr(compare, "REAL", tmp_path)
    with pytest.raises(SystemExit):
        compare.main(["--go", "--real"])


def test_keys_are_saved_privately_and_one_can_be_skipped(tmp_path):
    file = tmp_path / "ai-test-keys.env"
    compare.save_keys(file, {"gpt": "sk-abc", "muse": ""})
    compare.save_keys(file, {"gpt": "", "muse": "LLM_x"})
    assert dict(dotenv_values(file)) == {"GPT_KEY": "sk-abc", "MUSE_KEY": "LLM_x"}
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    with pytest.raises(ValueError):
        compare.save_keys(file, {"gpt": "a b"})


def test_a_full_run_reports_every_company_and_keeps_no_key(monkeypatch, tmp_path, capsys):
    photos, talks = compare.receipts()[:3], compare.chats()[:3]
    monkeypatch.setattr(compare, "KEYS", tmp_path / "keys.env")
    monkeypatch.setattr(compare, "RESULTS", tmp_path / "data" / "results.json")
    monkeypatch.setattr(compare, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(compare, "receipts", lambda: photos)
    monkeypatch.setattr(compare, "chats", lambda: talks)
    monkeypatch.setattr(compare, "chat_rules", lambda: "rules")
    monkeypatch.setattr(compare, "chat_form", lambda: {"required": []})
    (tmp_path / "data").mkdir()
    compare.save_keys(compare.KEYS, {"gpt": "sk-secret", "muse": "LLM_secret"})

    class Perfect:
        def ask(self, rules, text, form, image):
            if image:
                truth = next(p["truth"] for p in photos if p["path"].read_bytes() == image)
                return providers.Reply(truth, 1000, 100, 0.0002, 1.0)
            return providers.Reply({"intent": "small_talk", "products": [], "new_address": "", "reply": "أهلا بيك"}, 1000, 50, 0.0001, 1.0)

    def make(name, key):
        if name == "muse":
            class Refused:
                def ask(self, *job):
                    raise Stopped("المفتاح مرفوض")
            return Refused()
        return Perfect()
    monkeypatch.setattr(providers, "make", make)
    compare.main(["--go"])
    saved = json.loads(compare.RESULTS.read_text())["made_up"]
    assert saved["gpt"]["photos"]["transaction_reference"] == {"right": 3}
    assert saved["gpt"]["month_usd"] == pytest.approx(300 * (0.0002 + 8 * 0.0001))
    assert saved["muse"]["month_usd"] is None and saved["muse"]["failed"] == {"not asked": 6}
    assert "secret" not in compare.RESULTS.read_text() + capsys.readouterr().out


def test_a_free_key_that_is_asked_to_slow_down_gets_more_patience():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=BODIES["gemini"]) if len(seen) == 6 else httpx.Response(429, json={})
    assert providers.make("gemini", "k", transport=httpx.MockTransport(handler), wait=0).ask("r", "t", SCHEMA).data == {"x": "1"}
