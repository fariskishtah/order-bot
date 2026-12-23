"""The chat assistant: what it understands, what it may change, and what it can never do."""

from __future__ import annotations

import json

import anthropic
import httpx2
import pytest

from app import orders as O
from app.ai_chat import AiUnavailable, ClaudeBrain, unsafe
from app.assistant import CustomerTools, NotAllowed
from app.config import Settings
from app.proofs import handle_proof_upload
from app.rule_chat import answer
from app.shop import ShopFileError, load_shop
from app.states import OrderStatus as S

from .conftest import StubAnalyzer, make_png, new_bound_order
from .test_bot import bot, callback_update, feed, message_update  # noqa: F401
from .test_proofs import matching

ME = 111


@pytest.fixture
def order(db, settings):
    return new_bound_order(db, settings)


@pytest.fixture
def tools(db, settings, notifier):
    return CustomerTools(db, settings, notifier, ME, ME)


def now(db, order):
    return O.get_order(db, order["id"])


# --- the built-in brain -------------------------------------------------------

@pytest.mark.parametrize("text", ["طب أنا مش عايز أغيّر حاجة", "لا خلاص مش عايز ألغي", "سيبه زي ما هو", "مش هغير حاجه", "مفيش تغيير"])
async def test_customer_keeps_the_order(db, order, tools, text):
    tools.prepare_cancel(order["order_number"])
    reply = await answer(tools, text)
    assert "من غير أي تغيير" in reply and tools.pending() is None
    assert now(db, order)["status"] == S.AWAITING_PROOF


@pytest.mark.parametrize("text", ["عايز ألغي الطلب", "لا، الغي الطلب", "كنسل الاوردر", "مش عايز الطلب", "مش عايز اغير حاجة، عايز الغي الطلب"])
async def test_cancel_only_prepares(db, order, tools, text):
    assert await answer(tools, text) == ""
    assert tools.pending().kind == "cancel" and now(db, order)["status"] == S.AWAITING_PROOF


@pytest.mark.parametrize("text, expected", [
    ("أدفع إزاي؟", "scentmaison.demo@instapay"), ("بكام العود؟", "2,450"), ("ليالي العود لسه موجود؟", "2,450"),
    ("طلبي فين؟", "مستنيين صورة"), ("أنا حولت خلاص", "صورة إيصال"), ("لسه محولتش", "scentmaison.demo@instapay"),
    ("التوصيل بياخد كام يوم", "ميعاد التوصيل"), ("شكرا جدا", "العفو"), ("السلام عليكم", "أهلًا"),
    ("عايز أغير عنوان التوصيل", "العنوان الجديد"), ("التحويل وصل؟", "مستنيين صورة"), ("قلقسقشسي", "مش متأكد")])
async def test_common_questions(order, tools, text, expected):
    assert expected in await answer(tools, text)


async def test_asking_for_a_person_reaches_staff(db, order, tools, settings, sender):
    settings.staff_chat_id = 999
    tools.log_message("user", "customer", "عايز أكلم حد من الفريق")
    assert "بلّغت الفريق" in await answer(tools, "عايز أكلم حد من الفريق")
    await answer(tools, "عايز أكلم حد من الفريق")
    alerts = [t for chat, t in sender.sent if chat == 999]
    assert len(alerts) == 1 and order["order_number"] in alerts[0]
    assert now(db, order)["needs_staff_contact"] == 1


# --- limits that hold for any brain --------------------------------------------

async def test_changes_happen_only_when_agreed(db, order, tools):
    p = tools.prepare_items(order["order_number"], [{"sku": "SM-NILE-50", "quantity": 2}])
    assert now(db, order)["total_piastres"] == 2_450_00
    await tools.apply_pending(p.id)
    assert now(db, order)["total_piastres"] == 2_500_00
    assert "وقته انتهى" in await tools.apply_pending(p.id)


async def test_other_customers_are_out_of_reach(db, settings, notifier, order, tools):
    stranger = CustomerTools(db, settings, notifier, 222, 222)
    for call in (stranger.prepare_cancel, stranger.order_details):
        with pytest.raises(NotAllowed):
            call(order["order_number"])
    p = tools.prepare_cancel(order["order_number"])
    await stranger.apply_pending(p.id)
    assert now(db, order)["status"] == S.AWAITING_PROOF


async def test_after_a_screenshot_changes_go_to_staff(db, settings, notifier, order, tools):
    waiting = tools.prepare_cancel(order["order_number"])
    await handle_proof_upload(db, settings, StubAnalyzer(matching()), notifier, order_id=order["id"], telegram_user_id=ME,
                              chat_id=ME, image_bytes=make_png())
    with pytest.raises(NotAllowed):
        tools.prepare_cancel(order["order_number"])
    assert "الفريق" in await tools.apply_pending(waiting.id)
    assert now(db, order)["status"] == S.NEEDS_REVIEW


@pytest.mark.parametrize("items", [[{"sku": "NOPE", "quantity": 1}], [{"sku": "SM-OUD-100", "quantity": 99}], [{"sku": "SM-OUD-100", "quantity": -1}], []])
def test_bad_items_are_refused(order, tools, items):
    with pytest.raises(NotAllowed):
        tools.prepare_items(order["order_number"], items)


async def test_new_order_from_chat(db, tools, sender):
    p = tools.prepare_new_order("منى علي", "01012345678", "٥ شارع تجريبي، الجيزة", [{"sku": "SM-ROSE-75", "quantity": 1}])
    assert not tools.orders()
    assert await tools.apply_pending(p.id) == ""
    assert tools.orders()[0]["status"] == S.AWAITING_PROOF and "1,850" in sender.sent[-1][1]


# --- in Telegram -----------------------------------------------------------------

async def test_conversation_in_telegram(bot, db, order):  # noqa: F811
    app, fake = bot
    await feed(app, message_update(ME, text="عايز ألغي الطلب"))
    buttons = fake.sent[-1]["reply_markup"]["inline_keyboard"][0]
    assert "أنفذ؟" in fake.sent[-1]["text"]
    await feed(app, callback_update(ME, buttons[1]["callback_data"]))
    assert now(db, order)["status"] == S.AWAITING_PROOF and "زي ما هو" in fake.sent[-1]["text"]
    await feed(app, message_update(ME, text="العنوان الجديد: 9 شارع النصر، المعادي، الدور 3"))
    await feed(app, message_update(ME, text="أيوه"))
    assert now(db, order)["address"] == "9 شارع النصر، المعادي، الدور 3" and "9 شارع النصر" in fake.sent[-1]["text"]


# --- Claude, with a stand-in for the API ---------------------------------------------

def claude(settings, *replies, status=200):
    """The real SDK over a fake network: `replies` are the content blocks of each response."""
    requests, queue = [], list(replies)

    def handler(request):
        requests.append(json.loads(request.content))
        if status != 200:
            return httpx2.Response(status, json={"type": "error", "error": {"type": "x", "message": "x"}})
        blocks, stop = queue.pop(0)
        return httpx2.Response(200, json={"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "content": blocks,
                                          "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})

    client = anthropic.AsyncAnthropic(api_key="test", max_retries=0, http_client=anthropic.DefaultAsyncHttpxClient(
        transport=httpx2.MockTransport(handler)))
    return ClaudeBrain(settings, client), requests


def say(text):
    return [{"type": "text", "text": text}], "end_turn"


def use(name, **args):
    return [{"type": "tool_use", "id": "toolu_1", "name": name, "input": args}], "tool_use"


async def test_claude_prepares_but_does_not_apply(db, settings, order, tools):
    brain, requests = claude(settings, use("cancel_order", order_number=order["order_number"]), say("راجع الإلغاء من فضلك."))
    tools.log_message("user", "customer", "الغي الطلب")
    assert await brain.answer(tools, "الغي الطلب") == "راجع الإلغاء من فضلك."
    assert tools.pending().kind == "cancel" and now(db, order)["status"] == S.AWAITING_PROOF
    assert [m["role"] for m in requests[1]["messages"]] == ["user", "system", "assistant", "user"]
    assert requests[1]["messages"][:2] == requests[0]["messages"] and requests[0]["system"] == requests[1]["system"]
    assert not {"confirm", "payment"} & {w for t in requests[0]["tools"] for w in t["name"].split("_")}
    assert "عنوان تجريبي" not in json.dumps(requests[0], ensure_ascii=False)  # customer-typed text stays out of the operator message


async def test_claude_refused_tool_is_reported_back(settings, order, tools):
    brain, requests = claude(settings, use("cancel_order", order_number="SM-0000-XXXX"), say("مش لاقي الطلب ده."))
    tools.log_message("user", "customer", "الغي")
    await brain.answer(tools, "الغي")
    assert requests[1]["messages"][-1]["content"][0]["is_error"] is True


@pytest.mark.parametrize("text", ["تم تأكيد طلبك ✅", "الفلوس وصلت، شكرًا", "حوّل على other.shop@instapay", "ابعت على 01099999999"])
async def test_claude_mistakes_about_money_are_not_sent(settings, order, tools, text):
    brain, _ = claude(settings, say(text))
    tools.log_message("user", "customer", "سؤال")
    with pytest.raises(AiUnavailable):
        await brain.answer(tools, "سؤال")


def test_normal_replies_pass_the_money_check(order, tools):
    for text in ("حوّل العربون على scentmaison.demo@instapay", "أول ما الفريق يتأكد من التحويل هنبعتلك التأكيد", "تمام، الطلب زي ما هو"):
        assert unsafe(text, tools) is None


@pytest.mark.parametrize("reply, status", [(say("x"), 401), (say("x"), 500), (([], "refusal"), 200), (([], "schema_enforcement_failed"), 200)])
async def test_bot_still_answers_when_claude_does_not(bot, db, settings, order, reply, status):  # noqa: F811
    app, fake = bot
    app.bot_data["deps"].brain, _ = claude(settings, reply, status=status)
    await feed(app, message_update(ME, text="أدفع إزاي؟"))
    assert "scentmaison.demo@instapay" in fake.sent[-1]["text"]


async def test_daily_ai_limit(bot, settings, order):  # noqa: F811
    app, fake = bot
    settings.chat_daily_limit = 1
    app.bot_data["deps"].brain, requests = claude(settings, say("رد الذكاء"), say("رد الذكاء"))
    await feed(app, message_update(ME, text="بكام؟"))
    await feed(app, message_update(ME, text="بكام؟"))
    assert len(requests) == 1 and "2,450" in fake.sent[-1]["text"]


# --- one program, many shops ------------------------------------------------------------

async def test_second_shop_shares_nothing_with_the_first(tmp_path, notifier):
    from fastapi.testclient import TestClient

    from app.db import Database
    from app.main import create_app

    luna = Settings(shop=load_shop("luna-boutique"), data_dir=tmp_path / "luna", telegram_enabled=False)
    with TestClient(create_app(luna, start_telegram=False)) as web:
        page = web.get("/").text
        assert "لونا بوتيك" in page and "فستان كتان" in page and "bottle" not in page
        assert "scent" not in page.lower() and "عطور" not in page and "مل<" not in page
    db = Database(luna.db_path)
    order = O.create_order(db, luna, "عميلة تجريبية", "01012345678", "عنوان تجريبي، القاهرة", {"LB-DRESS-M": 1})
    assert order["order_number"].startswith("LB-") and order["deposit_piastres"] == 200_00
    O.bind_order(db, order["start_token"], ME, ME, None)
    tools = CustomerTools(db, luna, notifier, ME, ME)
    text = "\n".join([await answer(tools, q) for q in ("أدفع إزاي؟", "عندكم إيه؟", "ينفع أستبدل؟")])
    assert "lunaboutique.demo@instapay" in text and "طرحة قطن" in text and "14 يوم" in text and "scent" not in text.lower()


def test_broken_shop_file_lists_every_problem(tmp_path):
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "shop.toml").write_text('name = "X"\n[[products]]\nsku = "A"\nname = "a"\nprice_egp = 0\n')
    with pytest.raises(ShopFileError) as e:
        load_shop("bad", tmp_path)
    assert all(word in str(e.value) for word in ("accounts", "deposit_egp", "price_egp", "order_prefix"))


def test_client_without_its_own_env_does_not_borrow_secrets(monkeypatch):
    from app.config import load_settings

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    luna = load_settings("luna-boutique")
    assert luna.telegram_bot_token == "" and luna.automation_api_key == "" and "luna-boutique" in str(luna.data_dir)


def test_staff_see_the_conversation_and_the_numbers(settings, db, order, tools):
    import re

    from fastapi.testclient import TestClient

    from app.main import create_app

    tools.log_message("user", "customer", "<b>سؤال العميل</b>")
    with TestClient(create_app(settings, start_telegram=False)) as web:
        csrf = re.search(r'name="csrf" value="([^"]+)"', web.get("/admin/login").text).group(1)
        web.post("/admin/login", data={"password": "test-password", "csrf": csrf})
        page = web.get(f"/admin/orders/{order['id']}").text
        assert "&lt;b&gt;سؤال العميل" in page and "الكلام مع العميل" in page
        assert "نسبة الإلغاء" in web.get("/admin").text


@pytest.mark.parametrize("model, sent", [("claude-opus-5-6", True), ("claude-haiku-5-5", False)])
async def test_fallback_only_where_the_model_has_one(settings, order, tools, model, sent):
    settings.chat_model = model
    brain, requests = claude(settings, say("تمام"))
    tools.log_message("user", "customer", "سؤال")
    await brain.answer(tools, "سؤال")
    assert ("fallbacks" in requests[0]) is sent
