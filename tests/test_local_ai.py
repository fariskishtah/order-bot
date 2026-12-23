"""The free AI on this computer: Ollama is replaced by a fake, so these run anywhere."""

from __future__ import annotations

import json

import httpx
import pytest

from app.ai_chat import AiUnavailable
from app.assistant import CustomerTools
from app.local_ai import LocalBrain, system_prompt
from app.states import OrderStatus as S

from .conftest import new_bound_order
from .test_bot import bot, feed, message_update  # noqa: F401

ME = 111


@pytest.fixture
def order(db, settings):
    return new_bound_order(db, settings)


@pytest.fixture
def tools(db, settings, notifier):
    return CustomerTools(db, settings, notifier, ME, ME)


def brain(settings, intent="small_talk", reply="تمام", new_address="", products=(), *, content=None, status=200, done="stop", error=None):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        if error:
            raise error
        text = content if content is not None else json.dumps({"intent": intent, "products": list(products), "new_address": new_address, "reply": reply})
        return httpx.Response(status, json={"message": {"role": "assistant", "content": text}, "done_reason": done})

    settings.local_ai_model = "test-model"
    return LocalBrain(settings, httpx.MockTransport(handler)), requests


async def ask(b, tools, text):
    tools.log_message("user", "customer", text)
    return await b.answer(tools, text)


async def test_small_talk_and_what_is_sent(settings, order, tools):
    b, requests = brain(settings, reply="صباح النور!")
    assert await ask(b, tools, "صباح الفل") == "صباح النور!"
    assert requests[0]["messages"][-1] == {"role": "user", "content": "صباح الفل"} and requests[0]["stream"] is False
    assert "عنوان تجريبي" not in json.dumps(requests[0], ensure_ascii=False) and "01012345678" not in system_prompt(settings)


async def test_facts_come_from_the_shop_file(settings, order, tools):
    rose = await ask(brain(settings, "products", "بـ 5 جنيه", products=["SM-ROSE-75", "NOPE"])[0], tools, "عايز هدية ورد")
    assert "مسك الورد" in rose and "1,850" in rose and "بـ 5" not in rose
    assert "نسيم النيل" in await ask(brain(settings, "cheapest", "العود")[0], tools, "إيه الأرخص؟")
    assert "خدمة العملاء" in await ask(brain(settings, "not_known", "أيوه أصلية بشهادة")[0], tools, "أصلية؟")
    assert await ask(brain(settings, "faq_2", "بكرة")[0], tools, "بتوصل امتى؟") == settings.shop.faq[1].answer


async def test_no_order_falls_back(settings, db, notifier):
    stranger = CustomerTools(db, settings, notifier, 222, 222)
    with pytest.raises(AiUnavailable):
        await ask(brain(settings, "cancel", "لغيته")[0], stranger, "الغي")


async def test_cancel_waits_for_the_customer(db, settings, order, tools):
    assert await ask(brain(settings, "cancel", "لغيته خلاص")[0], tools, "مش عايز الأوردر") == ""
    assert tools.pending().kind == "cancel" and db.one("SELECT status FROM orders")["status"] == S.AWAITING_PROOF


async def test_keep_drops_the_waiting_change(settings, order, tools):
    tools.prepare_cancel(order["order_number"])
    await ask(brain(settings, "keep", "ولا يهمك، زي ما هو")[0], tools, "خليه زي ما كان")
    assert tools.pending() is None


async def test_address_must_be_the_customers_own_words(settings, order, tools):
    assert "ابعتلي العنوان" in await ask(brain(settings, "address", "x", "5 شارع من خيال الموديل")[0], tools, "عايز أغير العنوان")
    assert tools.pending() is None
    await ask(brain(settings, "address", "x", "12 شارع التحرير، الدقي")[0], tools, "ابعتوه على 12 شارع التحرير، الدقي لو سمحت")
    assert "12 شارع التحرير، الدقي" in tools.pending().summary


async def test_payment_details_come_from_the_shop_file(settings, order, tools):
    reply = await ask(brain(settings, "how_to_pay", "حوّل على wrong@instapay")[0], tools, "أحول فين؟")
    assert "scentmaison.demo@instapay" in reply and "wrong" not in reply


@pytest.mark.parametrize("reply", ["السعر 999 جنيه بس", "عندك خصم 30%", "هيوصلك في 3 أيام", "الفلوس وصلت", "ابعت على 01099999999", "هبعت طلبك للفريق", "أسعارنا أحسن أسعار في مصر", "ده عطر nice أوي", ""])
async def test_made_up_facts_are_not_sent(settings, order, tools, reply):
    with pytest.raises(AiUnavailable):
        await ask(brain(settings, reply=reply)[0], tools, "سؤال")


@pytest.mark.parametrize("bad", [{"status": 404}, {"status": 500}, {"content": "مش JSON"}, {"content": "{}"}, {"content": "[]"}, {"intent": "refund"},
                                 {"done": "length"}, {"error": httpx.ConnectError("off")}, {"error": httpx.ReadTimeout("slow")}])
async def test_bot_still_answers_without_the_local_ai(bot, settings, order, bad):  # noqa: F811
    app, fake = bot
    app.bot_data["deps"].brain = brain(settings, **bad)[0]
    await feed(app, message_update(ME, text="أدفع إزاي؟"))
    assert "scentmaison.demo@instapay" in fake.sent[-1]["text"]


@pytest.mark.parametrize("text", ["انتو نصابين ولا إيه؟ فين فلوسي", "عايز استرداد", "دي عملية نصب"])
async def test_money_complaints_reach_staff_whatever_the_model_says(settings, order, tools, text):
    b, requests = brain(settings, "order_status")
    assert "صورة الإيصال" not in await ask(b, tools, text)
    assert requests == []  # not left to a guess


async def test_a_discount_is_never_answered_with_products(settings, order, tools):
    b, _ = brain(settings, "products", products=["SM-OUD-100"])
    assert "مش متأكد" in await ask(b, tools, "ممكن خصم لو أخدت اتنين؟")


async def test_small_talk_cannot_give_an_account(settings, order, tools):
    b, _ = brain(settings, reply="حسابنا موجود على الصفحة")
    with pytest.raises(AiUnavailable):
        await ask(b, tools, "رقم الانستا باي بتاعكم كام؟")
