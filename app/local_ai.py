"""A free AI on the shop's own computer (Ollama). No account, no cost, and chats never leave the machine.

Small models understand people well and make up facts easily (delivery areas, guarantees, the cheapest item). So this one
only fills in a small form: what the customer wants and which products fit. Every fact, price and policy the customer reads
is written by the app from shop.toml. The model's own words are used for small talk only, and checked first.
"""

from __future__ import annotations

import json
import logging
import re

import httpx

from . import messages_ar as M
from .ai_chat import AiUnavailable, unsafe
from .assistant import CustomerTools, NotAllowed
from .config import Settings
from .money import format_egp
from .rule_chat import next_step, payment_text, simplify, to_staff
from .shop import Product
from .states import OrderStatus as S

log = logging.getLogger(__name__)

INTENTS = {
    "keep": "العميل مش عايز يغيّر أو يلغي حاجة، أو رجع في كلامه",
    "cancel": "العميل عايز يلغي طلبه أو مش هياخده",
    "address": "العميل عايز يغيّر عنوان التوصيل",
    "how_to_pay": "بيسأل يدفع أو يحوّل إزاي أو كام أو على أنهي حساب، ولسه مدفعش",
    "order_status": "بيقول إنه دفع أو حوّل خلاص، أو بيسأل الفلوس وصلت ولا الطلب اتأكد ولا فين طلبه",
    "staff": "شكوى أو منتج وصل غلط أو مكسور أو استرداد فلوس أو عايز يكلم إنسان أو يغيّر المنتجات اللي في الطلب",
    "products": "عايز ترشيح، أو بيسأل عن سعر أو مكونات أو الفرق بين المنتجات أو الموجود. حط في products أكواد المنتجات المناسبة",
    "cheapest": "بيسأل عن الأرخص أو حاجة سعرها أقل",
    "not_known": "بيسأل عن معلومة أو منتج أو خصم أو سياسة مش مكتوبة في المعلومات",
    "small_talk": "سلام أو شكر أو هزار أو كلام مالوش علاقة بالمحل",
}
NOT_SURE = "مش متأكد من المعلومة دي ومش عايز أقولك حاجة غلط. لو تحب حد من الفريق يرد عليك، اكتب: خدمة العملاء."


def intents(settings: Settings) -> dict[str, str]:
    """The common ones, plus one for each question in the shop's FAQ."""
    return INTENTS | {f"faq_{n}": f"سؤال زي: {f.question}" for n, f in enumerate(settings.shop.faq, 1)}


def schema(settings: Settings) -> dict:
    return {"type": "object", "properties": {
        "intent": {"type": "string", "enum": list(intents(settings))},
        "products": {"type": "array", "items": {"type": "string", "enum": [p.sku for p in settings.shop.products]}, "maxItems": 3},
        "new_address": {"type": "string"},
        "reply": {"type": "string"},
    }, "required": ["intent", "products", "new_address", "reply"]}


def system_prompt(settings: Settings) -> str:
    shop = settings.shop
    products = "\n".join(f"- {p.sku}: {p.name_ar} ({p.size})، {p.price_piastres / 100:g} جنيه، {p.notes_ar}"
                         + ("" if p.in_stock else " (خلصان)") for p in shop.products)
    meanings = "\n".join(f"- {k}: {v}" for k, v in intents(settings).items())
    return f"""أنت بتفهم رسايل عملاء {shop.name_ar}، {shop.business} في مصر، في الشات. اقرا آخر رسالة من العميل واملا JSON.

المنتجات (مفيش غيرها):
{products}

intent واحد من:
{meanings}

أمثلة:
"سيبك من الإلغاء" أو "خليه زي ما هو" = keep
"مش عايزه خلاص" أو "غالي عليا مش هاخده" = cancel
"ينفع أرجعه لو معجبنيش؟" = not_known (سؤال عن السياسة، مش طلب إلغاء)
"ينفع أدفع بالفيزا؟" = not_known (وسيلة دفع تانية)
"بعتلك الفلوس" = order_status

products: أكواد المنتجات اللي العميل يقصدها أو تناسبه، الأنسب الأول. فاضية لو مش products.
new_address: العنوان الجديد بنص كلام العميل لو كتبه، وإلا فاضي.
reply: في small_talk بس، جملة قصيرة بالعامية المصرية، الأسلوب: {shop.tone or 'ودود وبسيط'}، من غير أي معلومة عن المحل. غير كده فاضي."""


_PROMISES = re.compile(r"(?:بلغت|هبلغ|هبعت|هكلم|هسال|كلمت|هنبعت|هوصل)\w*(?:\s+\w+){0,3}\s+(?:لل|ال)?(?:فريق|مدير|اداره)|(?:احسن|افضل|ارخص)(?:\s+\w+)?\s+في\s+(?:مصر|السوق)")


_MONEY_COMPLAINT = re.compile(r"نصاب|نصب|فلوسي|استرداد|خدمه العملا")
_DISCOUNT = re.compile(r"خصم|تخفيض")
_ACCOUNT = re.compile(r"حساب|لينك|رابط|http|www|انستا")


def not_for_customers(reply: str, text: str) -> str | None:
    if _PROMISES.search(simplify(reply)):
        return "promised or claimed something the app did not do"
    if re.search(r"[؀-ۿ]", text) and re.search(r"[A-Za-z]{2,}", reply):
        return "mixed languages"
    if re.search(r"\d", reply) or len(reply) > 200 or _ACCOUNT.search(simplify(reply)):
        return "small talk with facts in it"
    return None


def describe(products: list[Product]) -> str:
    return "\n\n".join(f"{p.name_ar}{f' ({p.size})' if p.size else ''} — "
                       + (format_egp(p.price_piastres) if p.in_stock else "خلصان دلوقتي")
                       + (f"\n{p.notes_ar}" if p.notes_ar else "") for p in products)


class LocalBrain:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.system, self.schema = system_prompt(settings), schema(settings)
        self.client = httpx.AsyncClient(base_url=settings.local_ai_url, timeout=settings.local_ai_timeout_seconds, transport=transport)

    async def _ask(self, messages: list[dict]) -> dict:
        try:
            response = await self.client.post("/api/chat", json={
                "model": self.settings.local_ai_model, "messages": messages, "stream": False, "think": False, "format": self.schema,
                "keep_alive": "10m", "options": {"num_ctx": 4096, "num_predict": 300, "temperature": 0}})
            response.raise_for_status()
            body = response.json()
            if body.get("done_reason") == "length":
                raise AiUnavailable("the local AI's reply was cut off")
            data = json.loads(body["message"]["content"])
            if (data["intent"] not in intents(self.settings) or not isinstance(data["reply"], str)
                    or not isinstance(data["new_address"], str) or not isinstance(data["products"], list)):
                raise ValueError
            return data
        except httpx.HTTPStatusError as exc:
            raise AiUnavailable(f"local AI: HTTP {exc.response.status_code}") from exc
        except httpx.HTTPError as exc:
            raise AiUnavailable(f"local AI: {type(exc).__name__}") from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise AiUnavailable("the local AI did not fill in the form") from exc

    async def answer(self, tools: CustomerTools, text: str) -> str:
        if _MONEY_COMPLAINT.search(simplify(text)):  # an upset customer must reach a person, not a guess
            return await to_staff(tools, text)
        if _DISCOUNT.search(simplify(text)):
            return NOT_SURE
        waiting, order = tools.pending(), tools.active()
        state = {"orders": tools.brief(), "waiting_for_yes": waiting.summary if waiting else None}
        data = await self._ask([{"role": "system", "content": f"{self.system}\n\nطلبات العميل دلوقتي: {json.dumps(state, ensure_ascii=False)}"},
                                *tools.history(8)])
        reply, address = data["reply"].strip(), " ".join(data["new_address"].split())
        try:
            match data["intent"]:
                case "keep":
                    tools.drop_pending()
                    return f"تمام، ولا يهمك 👌 {'طلبك ' + order['order_number'] if order else 'كل حاجة'} زي ما هو من غير أي تغيير." + next_step(tools, order)
                case "order_status" if order and order["status"] == S.AWAITING_PROOF and not self.settings.kashier_on:
                    return ("لسه مستنيين صورة الإيصال علشان نأكد الطلب. ابعتها هنا، ولازم يكون باين فيها رقم العملية والتاريخ "
                            "(من More Details في إنستا باي). 📸")
                case "order_status" if order:
                    return f"طلب {order['order_number']}: {tools.status_line(order)}"
                case "cancel" if order:
                    tools.prepare_cancel(order["order_number"])
                    return ""
                case "address" if order and len(address) >= 8 and simplify(address) in simplify(text):
                    tools.prepare_address(order["order_number"], address)
                    return ""
                case "address" if order:
                    return "أكيد. ابعتلي العنوان الجديد كامل: المنطقة، الشارع، رقم العمارة والدور."
                case "how_to_pay":
                    return payment_text(tools, order)
                case "staff":
                    return await to_staff(tools, text)
                case "products":
                    by_sku = {p.sku: p for p in self.settings.shop.products}
                    chosen = [by_sku[s] for s in dict.fromkeys(data["products"]) if s in by_sku]
                    return ("ممكن يعجبك:" if chosen else "ده المتاح عندنا:") + "\n\n" + describe(chosen or list(by_sku.values()))
                case "cheapest":
                    stock = [p for p in self.settings.shop.products if p.in_stock]
                    if stock:
                        return "أقل سعر عندنا:\n\n" + describe([min(stock, key=lambda p: p.price_piastres)])
                    return NOT_SURE
                case "not_known":
                    return NOT_SURE
                case str() as name if name.startswith("faq_"):
                    return self.settings.shop.faq[int(name[4:]) - 1].answer
        except NotAllowed as exc:
            return await to_staff(tools, text, str(exc))
        if data["intent"] != "small_talk":  # e.g. "cancel" from someone without an order
            raise AiUnavailable(f"nothing to do for {data['intent']}")
        problem = unsafe(reply, tools) or not_for_customers(reply, text)
        if problem or not reply:
            raise AiUnavailable(problem or "empty reply")
        return reply
