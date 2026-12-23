# ابدأ من هنا

المشروع بوت بيستقبل طلبات المحل ويأكدها لما الفلوس توصل. الرحلة كلها في صورة واحدة: [order-journey-ar.png](docs/business/order-journey-ar.png).

## أول مرة على جهازك (ويندوز)

خطوات ويندوز لسه ما اتجربتش على جهاز حقيقي. لو حاجة وقفت، ابعت نص الغلطة.

1. نزّل [GitHub Desktop](https://desktop.github.com) وادخل بحسابك. بعدها `File > Clone repository` واختار `order-bot`.
2. نزّل Python 3.12 من [python.org](https://www.python.org/downloads/).
3. من GitHub Desktop: `Repository > Open in Command Prompt`، واكتب سطر سطر:

   ```
   py -3.12 -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   copy .env.example .env
   ```
4. افتح ملف `.env` بـ Notepad، وغيّر `ADMIN_PASSWORD` لباسورد من عندك، واحفظ.
5. اعمل بوت تجربة ليك من `@BotFather` على تيليجرام، وبعدها اكتب الأمر ده والصق التوكن لما يطلبه:

   ```
   .venv\Scripts\python -m app.manage set-token
   ```
6. شغّل البرنامج:

   ```
   .venv\Scripts\python -m app
   ```
7. افتح <http://127.0.0.1:8000> للمتجر، و<http://127.0.0.1:8000/admin> للوحة المحل. للقفل: `Ctrl+C`.

على ماك أو لينكس نفس الخطوات، بس `python3.12` بدل `py -3.12`، و`.venv/bin/python` بدل `.venv\Scripts\python`، و`cp` بدل `copy`.

## كل يوم

1. قبل الشغل: **Fetch origin** وبعدها **Pull**.
2. اشتغل على حاجة واحدة، وقول لصاحبك إنت في أنهي ملف.
3. جرّب إن كله سليم: `.venv\Scripts\python -m pytest -q`
4. اكتب جملة بتقول عملت إيه، ودوس **Commit** وبعدها **Push**.

لو التعديل كبير أو مش متأكد منه: `Branch > New branch`، وبعد الـ Push دوس **Create Pull Request** علشان التاني يبص عليه قبل ما يدخل.

## ممنوع يترفع هنا

- ملفات `.env` (كلمات السر والتوكنات)
- فولدرات `data` (طلبات العملاء وصور التحويلات)
- `clients/payment-test` (محل حقيقي برقم حقيقي)

الملف `.gitignore` بيمنعهم لوحده. ولو كلمة سر اترفعت بالغلط، مسحها مش كفاية: لازم تتغيّر.

## بوت واحد في مكان واحد

نفس البوت ما ينفعش يشتغل على جهازين مع بعض. كل واحد يجرّب ببوت بتاعه، وبوت المحل يشتغل على جهاز المحل أو السيرفر بس.

## فين إيه

| الفولدر | فيه إيه |
|---|---|
| `app` | البرنامج نفسه |
| `clients` | كل محل: منتجاته وأسعاره وكلامه. [إضافة محل](clients/README.md) |
| `n8n` | الـ workflows. [الشرح](n8n/README.md) |
| `deploy` | نقل محل لسيرفر. [الخطوات](deploy/README.md) |
| `tests` | التجارب اللي بتتأكد إن مفيش حاجة اتكسرت |
| `docs/business` | الشرح والأسعار والملفات اللي بتتوري لصاحب المحل |
