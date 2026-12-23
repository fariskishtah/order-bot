# إضافة محل جديد

كل محل له فولدر هنا، وفيه كل حاجة تخصه: الاسم، المنتجات، الأسعار، العربون، حساب إنستا باي، الأسئلة المتكررة وأسلوب الكلام. الكود نفسه مش بيتغير.

1. اعمل المحل:
   ```bash
   python -m app.manage new-client اسم-المحل-بالإنجليزي
   ```
2. افتح `clients/<الاسم>/shop.toml` وغيّر البيانات. الملف بيبدأ بمثال جاهز تعدّل عليه. لو التحويلات بتظهر برقم موبايل، ضيف الرقم في `accounts` كمان. ولما تبدأ شغل حقيقي خلّي `demo = false`.
3. اتأكد إن الملف سليم (بيقولك كل الغلطات مرة واحدة):
   ```bash
   python -m app.manage check-client <الاسم>
   ```
4. اعمل بوت جديد من BotFather للمحل ده، انسخ التوكن وشغّل:
   ```bash
   python -m app.manage --client <الاسم> set-token
   ```
5. الـ AI. المجاني: اكتب `LOCAL_AI_MODEL=gemma3:4b` في `clients/<الاسم>/.env` (محتاج Ollama على الجهاز). أو Claude بفلوس:
   ```bash
   python -m app.manage --client <الاسم> set-ai-key
   ```
6. شغّل المحل، وركّب الـ workflows بتاعته في n8n:
   ```bash
   python -m app --client <الاسم>
   ```
   ```bash
   python n8n/build.py --client <الاسم> --install
   ```

كل محل بيشتغل لوحده: بوت، قاعدة بيانات، باسورد ومفاتيح منفصلة. `clients/<الاسم>/.env` و`clients/<الاسم>/data` فيهم أسرار وبيانات عملاء، فمتبعتهمش لحد.

`luna-boutique` محل هدوم خيالي للتجربة.
