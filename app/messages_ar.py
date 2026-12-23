"""Customer-facing texts (Egyptian Arabic). Telegram messages use HTML parse mode."""

from __future__ import annotations

from html import escape

from .money import format_egp, left_after

_DEMO_NOTE = "⚠️ <b>ديمو بس:</b> ده حساب إنستا باي تجريبي ومش حقيقي. متحوّلش عليه أي فلوس حقيقية."

_DEMO_NOTE_REQUEST = "⚠️ <b>ديمو بس:</b> مفيش فلوس حقيقية. ابعت أي عنوان وهمي، مش عنوانك الحقيقي."


BUTTON_PAY = "💳 افتح إنستا باي"  # WhatsApp takes 20 characters on a button
QR_CAPTION = "أو صوّر الـ QR ده من موبايل تاني. المبلغ المطلوب: <b>{deposit}</b>، واكتبه بنفسك في إنستا باي."


def demo_note(settings) -> str:
    """The warning not to send money. Only for shops marked demo = true."""
    if not settings.shop.demo:
        return ""
    return "\n\n" + (_DEMO_NOTE_REQUEST if settings.kashier_on else _DEMO_NOTE)


def _size(item) -> str:
    return f" ({escape(item['size_label'])})" if item["size_label"] else ""


def order_summary(order, items, settings, received: int = 0) -> str:
    lines = [f"• {escape(i['name'])}{_size(i)} × {i['quantity']} — {format_egp(i['line_total_piastres'])}" for i in items]
    remaining = left_after(order["total_piastres"], max(received, order["deposit_piastres"]))
    part = f"\nوصل منه {format_egp(received)} ✅ وفاضل <b>{format_egp(order['deposit_piastres'] - received)}</b>" if 0 < received < order["deposit_piastres"] else ""
    own = settings.unique_deposit and order["deposit_piastres"] > min(settings.deposit_piastres, order["total_piastres"])
    return (
        f"🧾 <b>طلب رقم {escape(order['order_number'])}</b>\n"
        + "\n".join(lines)
        + f"\n\nالإجمالي: <b>{format_egp(order['total_piastres'])}</b>"
        f"\nالعربون المطلوب: <b>{format_egp(order['deposit_piastres'])}</b>{part}"
        f"\nالباقي عند الاستلام: {format_egp(remaining)}"
        + (_own_amount(order["deposit_piastres"] - received) if own else "")
    )


def _own_amount(due: int) -> str:
    piastres = f" بالقروش زي ما هو: <code>{due // 100}.{due % 100:02d}</code>" if due % 100 else " زي ما هو"
    return f"\n\n<i>المبلغ ده بتاع طلبك لوحدك، فحوّله{piastres} علشان نعرف تحويلك على طول. الزيادة البسيطة مخصومة من الباقي.</i>"


def how_to_pay(settings) -> str:
    if settings.kashier_on:
        return "💳 <b>ابعت هنا عنوان إنستا باي بتاعك</b>، زي \u2066name@instapay\u2069، وهيوصلك طلب دفع توافق عليه من تطبيقك."
    if settings.shop.pay_link:
        return (f"💳 دوس زرار <b>«{BUTTON_PAY}»</b> تحت، وهيفتحلك التحويل على حسابنا على طول من غير ما تكتب حاجة.\n"
                f"باسم: {escape(settings.recipient_holder_name)}")
    return (f"💳 <b>حوّل العربون على إنستا باي:</b>\n<code>{escape(settings.recipient_display)}</code>\n"
            f"باسم: {escape(settings.recipient_holder_name)}")


def welcome(order, items, settings, received: int = 0) -> str:
    first_name = escape(order["customer_name"].split()[0])
    ask = (f"فاضل {format_egp(order['deposit_piastres'] - received)} بس من العربون." if 0 < received < order["deposit_piastres"]
           else f"العربون المطلوب {format_egp(order['deposit_piastres'])}، والباقي عند الاستلام.")
    return (
        f"أهلًا بيك يا {first_name}! ✨ ده ملخص طلبك رقم {escape(order['order_number'])}:\n\n"
        f"{order_summary(order, items, settings, received)}\n\n"
        f"{ask}\n\n"
        f"{how_to_pay(settings)}{demo_note(settings)}\n\n"
        f"{'' if settings.kashier_on else '📸 ابعت صورة تحويل إنستا باي هنا بعد التحويل. '}ولو عندك أي سؤال، اكتبه عادي."
    )


ALREADY_BOUND_SAME_USER = "الطلب ده مربوط بحسابك بالفعل 👌 ده ملخصه تاني:"
BOUND_TO_OTHER_USER = (
    "الرابط ده اتفتح قبل كده من حساب {channel} تاني، فمش هنقدر نربطه بحسابك. "
    "لو ده طلبك، كلّم خدمة العملاء وهنساعدك."
)
INVALID_LINK = "الرابط ده مش صالح أو انتهى. اتأكد إنك فتحته من صفحة الطلب على الموقع."
START_WITHOUT_ORDER = (
    "أهلًا بيك في {shop} ✨\n"
    "علشان نربط طلبك، افتح زرار «كمّل على {channel}» من صفحة الطلب على الموقع.\n"
    "أو اكتبلي هنا وأنا أساعدك."
)
HELP = (
    "تقدر:\n"
    "• تكتب سؤالك عادي: حالة الطلب، الأسعار، طريقة الدفع، تعديل أو إلغاء.\n"
    "• تبعت صورة تحويل إنستا باي للطلب المختار.\n"
    "• تضغط أو تكتب «حالة الطلب» علشان تعرف وصلنا لفين.\n"
    "• تضغط أو تكتب «طلباتي» لو عندك أكتر من طلب وعايز تختار."
)
UNSUPPORTED_FILE = (
    "معلش، الملف ده مش مدعوم. ابعت <b>صورة</b> (JPG أو PNG أو WEBP) لتحويل إنستا باي، "
    "سواء كصورة عادية أو كملف صورة، وحجمها أقل من {max_mb} ميجا."
)
INVALID_IMAGE = "معلش، مش قادرين نفتح الصورة دي. جرّب تبعتها تاني كصورة JPG أو PNG."
RECEIVED = "استلمنا الصورة لطلب {order_number}، وجاري مراجعة التحويل. ⏳"
SAME_IMAGE_AGAIN = "الصورة دي وصلتنا قبل كده لطلب {order_number}، ومش محتاج تبعتها تاني. 👍"
NEEDS_REVIEW = (
    "شكرًا! بيانات الصورة وصلت لفريقنا، وهيتأكدوا من وصول التحويل في الحساب ويأكدولك الطلب في أقرب وقت. 🙏"
)
UNCLEAR_IMAGE = "الصورة محتاجة توضيح، من فضلك ابعتها مرة تانية. 📸 (اتأكد إن المبلغ والتاريخ ورقم العملية باينين)"
FULL_RECEIPT_NEEDED = (
    "وصلت الصورة، شكرًا! 🙏 أول ما الفلوس تظهر في حسابنا هنأكدلك الطلب.\n\n"
    "علشان نأكد أسرع: افتح نفس التحويل في إنستا باي ودوس <b>More Details</b>، وابعتلنا <b>رقم العملية (Reference)</b> "
    "مكتوب أو في صورة.\n\nمتحوّلش تاني. 👌"
)
PART_PAYMENT = (
    "وصلنا لحد دلوقتي <b>{received}</b> ✅ وفاضل <b>{due}</b> علشان نأكد الطلب.\n\n"
    "حوّل الباقي بس، ومن نفس الحساب، وهنضيفه على اللي وصل. لو ما جالكش تأكيد خلال كام دقيقة، ابعتلنا صورته هنا. 🙏"
)
PART_SEEN = (
    "وصلت الصورة، شكرًا! 🙏 المبلغ اللي فيها <b>{found}</b> والمطلوب <b>{required}</b>.\n\n"
    "لو ده جزء من العربون، حوّل الباقي بس وهنجمعهم مع بعض أول ما يظهروا في حسابنا. ولو حوّلته خلاص، ابعتلنا صورته."
)
STILL_REVIEWING = (
    "لسه بنراجع تحويل طلب <b>{order_number}</b>، ومش ناسيينك. 🙏\n\nمتحوّلش تاني. لو تقدر، ابعتلنا رقم العملية (Reference) "
    "من <b>More Details</b> في إنستا باي، وده بيسرّع التأكيد."
)
REFERENCE_NEEDS_PHOTO = "وصل الرقم، شكرًا! 🙏 ابعت كمان صورة التحويل هنا علشان نراجعهم مع بعض. 📸"
REFERENCE_SAVED = "سجّلنا رقم العملية ✅ أول ما الفلوس تظهر في حسابنا هنأكدلك الطلب. متحوّلش تاني. 👌"
REFERENCE_USED = "رقم العملية ده مسجّل على طلب تاني. راجعه من More Details في إنستا باي وابعته تاني. 🙏"
MISMATCH_INTRO = "في حاجة مش مظبوطة في التحويل ده:"
MISMATCH_OUTRO = "من فضلك راجع التحويل وابعت صورة تانية. 🙏"
STAFF_ASSIST = (
    "معلش، لسه مش قادرين نطابق التحويل. ولا يهمك، فريق خدمة العملاء هيتواصل معاك قريب علشان نكمّل الطلب سوا. 💛"
)
ALREADY_CONFIRMED = "طلبك {order_number} متأكد بالفعل ✅ مش محتاج تبعت صور تانية."
ORDER_CANCELLED = "الطلب {order_number} ملغي، فمش هنقدر نستلم صور ليه."
ALREADY_UNDER_REVIEW = "الصورة اللي بعتها لطلب {order_number} لسه بتتراجع من فريقنا. هنبلغك أول ما نخلص. ⏳"
STILL_PROCESSING = "لسه بنراجع الصورة اللي فاتت لطلب {order_number}، استنى لحظة. ⏳"
NO_ACTIVE_ORDER = "مفيش طلب مختار دلوقتي. افتح رابط الطلب من الموقع، أو اضغط «طلباتي» واختار الطلب."
CHOOSE_ORDER = "عندك أكتر من طلب. اختار الطلب اللي هتبعت له صورة التحويل:"
ACTIVE_ORDER_SET = "تمام ✅ الطلب المختار دلوقتي: {order_number}. أي صورة تحويل هتبعتها هتتسجل على الطلب ده."
ACTIVE_ORDER_HINT = "\n\n(الطلب المختار: {order_number} — لو عايز تغيّره اكتب «طلباتي»)"
CONFIRMED = "تم تأكيد طلبك بنجاح. ✅🎉\nطلب رقم {order_number} — هنتواصل معاك لتحديد ميعاد التوصيل، والباقي {remaining} عند الاستلام."
REPLACEMENT_REQUESTED = "محتاجين صورة تحويل تانية لطلب {order_number}.\nالسبب: {reason}\nابعت الصورة الجديدة هنا. 📸"
PROOF_REJECTED = "للأسف مش قادرين نقبل صورة التحويل لطلب {order_number}.\nالسبب: {reason}\nلو حوّلت فعلًا، ابعت صورة أوضح أو كلّمنا."
CANCELLED = "تم إلغاء طلبك رقم {order_number}.{reason_part}\nلو في أي استفسار، فريقنا موجود."

REMINDER = (
    "تذكير بسيط بطلبك {order_number} 🌸\nلسه مستنيين صورة تحويل العربون ({deposit}) على:\n<code>{recipient}</code>\n\n"
    "لو حوّلت خلاص، ابعت الصورة هنا. 📸"
)
PART_REMINDER = (
    "تذكير بسيط بطلبك {order_number} 🌸\nوصلنا منك <b>{received}</b> ✅ وفاضل <b>{due}</b> بس من العربون، على:\n<code>{recipient}</code>\n\n"
    "لو حوّلت الباقي خلاص، ابعت صورته هنا. 📸"
)
PAY_REMINDER = "تذكير بسيط بطلبك {order_number} 🌸\n{next}"
EXPIRED = (
    "طلبك {order_number} اتلغى لأن صورة التحويل ما وصلتناش في الوقت المحدد.\n"
    "لو كنت حوّلت فعلًا، ابعت صورة التحويل هنا وهنرجّع الطلب. ولو لسه عايز الطلب، اعمله تاني من الموقع. 💛"
)
STAFF_ALERT = (
    "🔔 <b>طلب {order_number} محتاج منك إجراء</b>\n{reason}\n\nالإجمالي: {total}\nالعربون: {deposit}\n\n"
    "اتأكد إن التحويل وصل الحساب قبل ما تأكد:\n{link}"
)
STAFF_PART_CAME = " (وصل منه {received}، وفاضل {due})"
STAFF_REASONS = {
    "not_received": "⚠️ الصورة شكلها سليم، بس مفيش رسالة من البنك إن الفلوس وصلت.",
    "match": "بيانات الصورة مطابقة. فاضل تتأكد إن الفلوس وصلت.",
    "flagged": "⚠️ الصورة أو رقم العملية مستخدمين قبل كده.",
    "incomplete": "التحويل شكله سليم، بس العميل ما بعتش صورة فيها رقم العملية والتاريخ. راجع الحساب بنفسك.",
    "uncertain": "في بيانات ناقصة أو مش واضحة في الصورة.",
    "analysis_failed": "تحليل الصورة فشل، راجعها بنفسك.",
    "staff_contact": "☎️ العميل فشل أكتر من مرة، ومحتاج حد يكلمه.",
    "stalled": "☎️ العميل بعت صورة مش مقبولة وبعدها سكت. ممكن يكون حوّل فعلًا، كلّمه.",
}
MONEY_WITHOUT_ORDER = (
    "💰 <b>وصل تحويل {amount} ومش عارفين تبع أنهي طلب</b>\nمن: {payer}\nالوقت: {time}\n\nالأقرب:\n{orders}\n\n"
    "دوس على الطلب الصح وهيتحسب له. لو التحويل ده مش تبع طلب، سيبه."
)
STAFF_BUTTON_BELONGS = "✅ تبع {order_number}"
STAFF_BUTTON_ARRIVED = "✅ الفلوس وصلت، أكّد"
STAFF_BUTTON_SURE = "أيوه، شفتها في حساب البنك"
STAFF_BUTTON_PICTURE = "🖼 الصورة"
STAFF_BUTTON_ANOTHER = "📸 اطلب صورة تانية"
STAFF_ARE_YOU_SURE = "طلب {order_number}: شفت {deposit} في حساب البنك نفسه، مش في الصورة؟"
STAFF_DONE = "تمام، {order_number} اتأكد والعميل اتبلّغ. ✅"
STAFF_ASKED = "طلبنا من العميل صورة تانية لطلب {order_number}. 📸"
STAFF_ANOTHER_REASON = "محتاجين صورة أوضح للتحويل، ويكون رقم العملية ظاهر فيها."
STAFF_NO_PICTURE = "مفيش صورة محفوظة للطلب ده."
STAFF_MONEY_RESULTS = {
    "confirmed": "تمام، {order_number} اتأكد والعميل اتبلّغ. ✅",
    "part": "اتحسب لطلب {order_number}، وطلبنا من العميل الباقي.",
    "extra": "اتسجّل كفلوس زيادة على طلب {order_number}. اتفق مع العميل: تترد ولا تتخصم عند الاستلام.",
    "taken": "التحويل ده اتحسب لطلب قبل كده.",
    "busy": "بنقرا صورة طلب {order_number} دلوقتي. دوس تاني كمان لحظات.",
    "closed": "طلب {order_number} ملغي ومش هينفع يتفتح. كلّم العميل علشان الفلوس.",
}
BANK_SILENT = (
    "🔕 <b>رسايل البنك شكلها واقفة</b>\n{count} عملاء بعتوا صور سليمة ومفيش ولا رسالة وصلت من البنك بعدهم.\n\n"
    "اتأكد إن موبايل البنك شغال وعليه نت، وراجع الحساب بنفسك لحد ما ترجع."
)
BANK_UNREADABLE = (
    "📩 <b>رسالة من البنك مقدرتش أقراها</b>\nشكلها فلوس دخلت، بس مكتوبة بطريقة مختلفة، فمتحسبتش لأي طلب.\n\n"
    "افتح إنستا باي وراجع آخر التحويلات بنفسك، وبلّغ اللي مركّب النظام."
)
N8N_SILENT = "⚙️ n8n واقف من كام دقيقة. البرنامج بيعمل التذكيرات والتنبيهات بنفسه لحد ما يرجع."
DIGEST_MONEY = (
    "\n\n🏦 <b>اتحسب في آخر 24 ساعة: {total} ({count} تحويل)</b>\n<code>{lines}</code>\n\n"
    "افتح إنستا باي وقارن. لو في سطر هنا مش موجود عندك في الحساب، متشحنش طلبه."
)
DAY_FILE = "📗 طلبات {shop} يوم {day}\n\nطلبات جديدة: {ordered}\nاتأكد: {confirmed}"
SHEET_SILENT = "⚠️ <b>Google Sheet مش بيرد</b>\n\nالطلبات محفوظة وشغالة عادي، وهتتبعت للشيت أول ما يرجع. لو مسحت الشيت أو الـ deployment، وصّله تاني من صفحة «شيت الطلبات»."
DIGEST = (
    "📋 <b>ملخص {shop}</b>\n\n✅ اتأكد النهارده: {confirmed} (منهم {automatic} لوحدهم)\n"
    "👀 مستني قرارك: {waiting}\n💰 تحويلات مش معروف لمين: {unplaced}"
)
STAFF_HANDOFF = "💬 <b>عميل عايز حد يكلمه</b>\n{who}\n\nالسبب: {reason}\n\n<b>آخر الكلام:</b>\n{talk}"
CONFIRM_CHANGE = "قبل ما أنفذ، راجع:\n\n{summary}\n\nأنفذ؟"
BUTTON_YES = "✅ أيوه، نفّذ"
BUTTON_NO = "لأ، سيبه زي ما هو"
MY_ID = "رقم المحادثة دي: <code>{chat_id}</code>"

STATUS_LINES = {
    "AWAITING_CUSTOMER_START": "مستنيين تفتح الشات من صفحة الطلب.",
    "AWAITING_PROOF": "مستنيين صورة تحويل العربون.",
    "PROCESSING_PROOF": "بنراجع الصورة اللي بعتها دلوقتي.",
    "NEEDS_REVIEW": "الصورة وصلت، وفريقنا بيتأكد من وصول التحويل.",
    "CONFIRMED": "طلبك متأكد ✅",
    "CANCELLED": "الطلب ملغي.",
}

# Customer-facing explanations for clear mismatches (keyed by rule-check key).
MISMATCH_REASONS = {
    "status": "التحويل في الصورة لسه ما اكتملش أو فشل.",
    "amount": "المبلغ اللي في الصورة ({found}) أقل من العربون المطلوب ({required}).",
    "recipient": "التحويل رايح لحساب غير حساب {shop}. الحساب الصح: {expected}",
    "date": "تاريخ التحويل أقدم من وقت عمل الطلب، فغالبًا دي صورة تحويل قديم.",
}

# InstaPay request to pay (Kashier)
PAY_NEEDS_ADDRESS = "مستنيين عنوان إنستا باي بتاعك، زي \u2066name@instapay\u2069 علشان نبعتلك طلب دفع العربون."
PAY_WAITING = "بعتنا طلب دفع العربون على \u2066{address}\u2069. وافق عليه من تطبيقك، والطلب هيتأكد لوحده."
PAY_SENT = ("بعتنالك طلب دفع بـ {amount} على \u2066{address}\u2069 ✅\nافتح تطبيق إنستا باي أو البنك ووافق عليه، "
            "وطلبك {order_number} هيتأكد لوحده. مش محتاج تبعت صورة.")
PAY_UNKNOWN = ("بعتنا طلب دفع بـ {amount} على \u2066{address}\u2069، بس لسه ما جالناش تأكيد إنه وصلك. لو ظهر في تطبيقك وافق عليه مرة واحدة. "
               "ولو ما ظهرش بعد شوية، اكتب: خدمة العملاء.")
PAY_ALREADY_WAITING = "في طلب دفع شغال بالفعل لطلبك {order_number}. وافق عليه من تطبيقك. ولو العنوان كان غلط، اكتب: خدمة العملاء."
PAY_SHOP_ADDRESS = "ده عنوان المحل 😊 محتاجين عنوان إنستا باي بتاعك إنت، علشان نبعتلك طلب الدفع عليه."
PAY_FAILED = {
    "20101": "عنوان إنستا باي ده مش مسجل. راجعه وابعته تاني زي \u2066name@instapay\u2069.",
    "20201": "طلب الدفع اترفض من تطبيقك. لو لسه عايز تكمّل، ابعت عنوان إنستا باي تاني وهنبعتلك طلب جديد.",
    "20502": "طلب الدفع اترفض من تطبيقك. لو لسه عايز تكمّل، ابعت عنوان إنستا باي تاني وهنبعتلك طلب جديد.",
    "20202": "وقت طلب الدفع خلص. ابعت عنوان إنستا باي تاني وهنبعتلك طلب جديد.",
    "20503": "وقت طلب الدفع خلص. ابعت عنوان إنستا باي تاني وهنبعتلك طلب جديد.",
    "20204": "البنك بتاعك رفض العملية. جرّب عنوان إنستا باي تاني، أو كلّم البنك.",
}
PAY_FAILED_OTHER = "معلش، طلب الدفع ما كملش. ابعت عنوان إنستا باي تاني نجرّب مرة كمان، أو اكتب: خدمة العملاء."
MONEY_ALERT = "💰 <b>طلب {order_number}: فلوس محتاجة مراجعة</b>\n{note}\n\nراجع حساب Kashier قبل أي إجراء:\n{link}"
MONEY_BACK = "Kashier سجّلت رجوع فلوس للعميل. الطلب زي ما هو، قرّر هتعمل فيه إيه."
MONEY_ODD = "وصلت دفعة مبلغها أو عملتها أو كودها مش مظبوط، فالطلب ما اتأكدش."
MONEY_TWICE = "وصلت دفعة تانية لطلب متأكد بالفعل. غالبًا العميل محتاج يسترد فلوس."
MONEY_FOR_CANCELLED = "العميل دفع بعد ما الطلب اتلغى. رجّع الفلوس أو اتفق معاه."
MONEY_NO_ANSWER = "طلب الدفع مالوش نتيجة لحد دلوقتي. راجعه عند Kashier. لو ما اتدفعش، اقفله من صفحة الطلب علشان العميل يجرّب تاني."

BUTTON_STATUS = "📦 حالة الطلب"
BUTTON_ORDERS = "🗂️ طلباتي"
