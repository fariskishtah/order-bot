"""The built-in brain: no key, no cost, no internet. Understands common Egyptian Arabic requests.

It answers when no Claude key is set, when Claude is unreachable, and after the daily limit.
When it is not sure, it says so and offers a person.
"""

from __future__ import annotations

import re
import unicodedata

from . import messages_ar as M
from . import orders as O
from .assistant import CustomerTools, NotAllowed
from .db import on_whatsapp
from .money import format_egp
from .states import OrderStatus as S


def simplify(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower().replace("ـ", "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.translate(str.maketrans("أإآٱىةؤئ", "اااايهوي"))
    text = re.sub(r"(.)\1{2,}", r"\1", text)
    return " ".join(re.sub(r"[^\w\s:.+/-]", " ", text).split())


NOT = r"\b(?:مش|ماعدتش|مبقتش)\s*(?:عايز|عاوز|عايزه|عاوزه|حابب|حابه|محتاج|محتاجه|ناوي)?\s*"
CHANGE = r"\b(?:اغير|تغير|تغيير|هغير|(?<!من )غير|اعدل|هعدل|تعديل|عدل|ابدل|بدل|تبديل)(?:ه|ها|لي|وا)?\b"
CANCEL = r"\b(?:الغي|هلغي|الغاء|تلغي|يلغي|نلغي|الغو|كنسل|اكنسل|هكنسل|cancel)(?:ه|ها|لي|وه)?\b"
YES = re.compile(r"^(?:ايوه|ايوا|اه|اه تمام|تمام|موافق|موافقه|نعم|اكيد|ok|okay|yes|نفذ|ماشي|ايوه نفذ|تمام نفذ)$")
NO = re.compile(r"^(?:لا|لاء|لا شكرا|no|بلاش|لا خلاص|لا بلاش|خلاص لا|سيبه|الغي التعديل)$")
KEEP = re.compile(rf"{NOT}{CHANGE}|{NOT}{CANCEL}|زي ما ه|من غير تغيير|مفيش (?:تغيير|تعديل)|خلاص كده|سيبه كده|سيب الطلب|خلي الطلب")
STAFF = re.compile(r"خدمه العملا|موظف|حد يكلمني|اكلم حد|عايز حد|بني ادم|حد من عندكم|شكوي|(?<!مفيش )(?<!مافيش )مشكله|اتنصب|نصب|استرداد|فلوسي")
DROP_ORDER = re.compile(rf"{CANCEL}|(?:مش عايز|مش عاوز|مش عايزه|مش محتاج)\s*(?:الطلب|الاوردر|حاجه خلاص)")
ADDRESS = re.compile(r"عنوان")
NOT_PAID_YET = re.compile(r"(?:ما|م)\s?(?:حولتش|دفعتش)|لسه هحول|لسه مح")
PAID = re.compile(r"\b(?:حولت|دفعت|بعت الفلوس|بعتلكم|تم التحويل)")
ARRIVED = re.compile(r"(?:تحويل|فلوس|صوره|عربون)\w*\s+(?:وصل|اتاكد)|وصل\w*\s+(?:ال)?(?:تحويل|فلوس|صوره)")
HOW_TO_PAY = re.compile(r"ادفع|احول|الدفع|دفع|انستا|instapay|عربون|رقم الحساب|تحويل|حولتش|دفعتش")
STATUS = re.compile(r"حاله|وصلتو|فين|اتاكد|تاكد|طلبي|الاوردر|اوردري|امتي|status")
PRODUCTS = re.compile(r"بكام|سعر|اسعار|\bكام\b|منتج|عندكم|متاح|متوفر|المجموعه|كتالوج|ايه الموجود|اطلب|طلب جديد|اشتري")
HELLO = re.compile(r"^(?:اهلا|هاي|hi|hello|السلام|سلام|صباح|مسا|ازيك|الو|مرحبا)")
THANKS = re.compile(r"شكرا|متشكر|تسلم|ميرسي|thanks|حبيبي")


def catalogue(shop) -> str:
    return "\n".join(f"• {p.name_ar}{f' ({p.size})' if p.size else ''} — "
                     + (format_egp(p.price_piastres) if p.in_stock else "خلصان دلوقتي")
                     + (f"\n  {p.notes_ar}" if p.notes_ar else "") for p in shop.products)


def _paid_a_part(tools: CustomerTools, order) -> str:
    """"30 came, 70 left", or "" for everybody else."""
    paid = O.money_received(tools.db, order["id"]) if order else 0
    return f"وصلنا منك {format_egp(paid)} ✅ وفاضل {format_egp(order['deposit_piastres'] - paid)} من العربون" if order and 0 < paid < order["deposit_piastres"] else ""


def payment_text(tools: CustomerTools, order) -> str:
    s, part = tools.settings, _paid_a_part(tools, order)
    if s.kashier_on:
        return (f"العربون {format_egp(order['deposit_piastres'] if order else s.deposit_piastres)}، والباقي عند الاستلام.\n"
                + (tools.status_line(order) if order else M.PAY_NEEDS_ADDRESS)
                + ("\n\n⚠️ ده ديمو بس: مفيش فلوس حقيقية." if s.shop.demo else ""))
    return ((f"{part}.\n" if part else f"العربون {format_egp(order['deposit_piastres'] if order else s.deposit_piastres)}، والباقي عند الاستلام.\n")
            + (f"دوس زرار «{M.BUTTON_PAY}» تحت.\n" if s.shop.pay_link else f"حوّله على إنستا باي:\n{s.recipient_display}\n")
            + f"باسم: {s.recipient_holder_name}\n\n"
            "وبعدها ابعت هنا صورة التحويل، ولو تقدر ابعت رقم العملية معاها. 📸"
            + ("\n\n⚠️ ده ديمو بس: متحوّلش أي فلوس حقيقية." if s.shop.demo else ""))


def next_step(tools: CustomerTools, order) -> str:
    if order is None:
        return ""
    if order["status"] == S.AWAITING_PROOF and not tools.settings.kashier_on:
        if part := _paid_a_part(tools, order):
            return f"\n{part}، وبعدها نأكد الطلب."
        return f"\nفاضل بس صورة تحويل العربون ({format_egp(order['deposit_piastres'])}) علشان نأكد الطلب."
    return "\n" + tools.status_line(order)


async def to_staff(tools: CustomerTools, reason: str, intro: str = "") -> str:
    told = (await tools.contact_staff(reason))["staff_told"]
    phone = tools.settings.shop.support_phone
    ending = "بلّغت الفريق، وهيتواصلوا معاك قريب. 💛" if told else "مش قادر أوصل للفريق من هنا دلوقتي، جرّب تاني بعد شوية."
    return f"{intro}\n{ending}".strip() + (f"\nوممكن تكلمهم على: {phone}" if phone else "")


async def answer(tools: CustomerTools, text: str) -> str:
    t, shop, order = simplify(text), tools.settings.shop, tools.active()

    rest = KEEP.sub(" ", t)
    if rest != t and (re.search(CHANGE, rest) or re.search(CANCEL, rest)):
        t = rest  # "I don't want to change it, I want to cancel"
    if KEEP.search(t) or (NO.match(t) and tools.pending()):
        tools.drop_pending()
        number = f"طلبك {order['order_number']}" if order else "كل حاجة"
        return f"تمام، ولا يهمك 👌 {number} زي ما هو من غير أي تغيير." + next_step(tools, order)
    if STAFF.search(t):
        return await to_staff(tools, text)
    faq = next((f for f in shop.faq if any(simplify(k) in t for k in f.keywords)), None)
    try:
        if ADDRESS.search(t) and order:
            given = re.search(r"عنوان[^:]*:\s*(.{8,})", " ".join(text.split()))
            if given:
                tools.prepare_address(order["order_number"], given.group(1))
                return ""
            if re.search(CHANGE, t) or "جديد" in t:
                return "أكيد. ابعت العنوان بالشكل ده:\nالعنوان الجديد: المنطقة، الشارع، رقم العمارة والدور"
        if DROP_ORDER.search(t):
            if order is None:
                return "مفيش طلب مربوط بحسابك علشان نلغيه."
            tools.prepare_cancel(order["order_number"])
            return ""
        if re.search(CHANGE, t) and order:
            return await to_staff(tools, text, "تعديل المنتجات محتاج حد من الفريق يظبطه معاك.")
    except NotAllowed as exc:
        return await to_staff(tools, text, str(exc))
    if faq:
        return faq.answer
    named = [p for p in shop.products if simplify(p.name_ar) in t or (p.name_en and p.name_en.lower() in t)]
    if named:
        return "\n\n".join(f"{p.name_ar}{f' ({p.size})' if p.size else ''}: "
                           + (format_egp(p.price_piastres) if p.in_stock else "خلصان دلوقتي") + f"\n{p.notes_ar}" for p in named)
    if order and ARRIVED.search(t):
        return f"طلب {order['order_number']}: {tools.status_line(order)}"
    if PAID.search(t) and not NOT_PAID_YET.search(t):
        if order and order["status"] == S.AWAITING_PROOF and tools.settings.kashier_on:
            return "لو وافقت على طلب الدفع، الطلب هيتأكد لوحده أول ما الدفع يوصل. ولو حوّلت بنفسك، ابعت هنا صورة الإيصال. 📸"
        if order and order["status"] == S.AWAITING_PROOF:
            return "تمام! ابعت هنا صورة إيصال إنستا باي اللي فيها رقم العملية والتاريخ، وهنراجعها على طول. 📸"
        if order:
            return f"طلب {order['order_number']}: {tools.status_line(order)}"
    if HOW_TO_PAY.search(t):
        return payment_text(tools, order)
    if PRODUCTS.search(t):
        return f"ده المتاح عندنا في {shop.name_ar}:\n\n{catalogue(shop)}\n\nتقدر تطلب من صفحة المتجر على الموقع."
    if STATUS.search(t):
        return (f"طلب {order['order_number']}: {tools.status_line(order)}" if order
                else M.START_WITHOUT_ORDER.format(shop=shop.name, channel="واتساب" if on_whatsapp(tools.user_id) else "تيليجرام"))
    if THANKS.search(t):
        return "العفو! تحت أمرك في أي وقت. 🌸"
    if HELLO.search(t):
        return f"أهلًا بيك في {shop.name_ar} ✨ أقدر أساعدك في إيه؟" + next_step(tools, order)
    return ("معلش، مش متأكد إني فهمتك صح. " + M.HELP + "\n• لو عايز حد من الفريق يكلمك، اكتب: خدمة العملاء.")
