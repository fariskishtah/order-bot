# 3-minute live demo script

**Setup (before the audience arrives)**

1. Start the app: `python -m app`. The admin header should show **تيليجرام متصل** (Telegram connected).
2. `python -m app.manage reset-demo` (type `RESET`), then `python -m app.manage seed`. Seed adds the prior order whose reference the "reused reference" scenario will hit.
3. Admin → **لوحة الديمو** → select **١. بيانات تحويل مطابقة** (Matching).
4. Put `01_matching_transfer.png` and `02_amount_below_deposit.png` on the phone, or have Telegram Desktop ready to send them.
5. Open two windows: the storefront (customer) and the admin dashboard (staff). Keep the phone with Telegram visible.

---

**0:00 – Create an order** *(storefront)*
> "This is the brand's store. A customer picks a perfume and checks out."

Choose *ليالي العود* × 1, enter a fictional name, phone and address, and click **أكّد الطلب**. Point at the order number, the total, the **100 ج.م deposit** and the balance due on delivery.

**0:30 – Open the Telegram deep link** *(phone)*
> "Instead of waiting 2–3 hours for a call, the customer continues on Telegram right away."

Tap **كمّل على تيليجرام**, then **Start**.

**0:45 – Deposit instructions** *(phone)*
> "The bot greets them in Egyptian Arabic, repeats the order, and gives the InstaPay destination, clearly marked demo-only."

Show the summary and the "ابعت صورة تحويل إنستا باي هنا" prompt.

**1:00 – Upload the screenshot** *(phone)*
Send `01_matching_transfer.png`. Two replies arrive: *received* and *our team is verifying*.

**1:15 – What staff see** *(admin)*
> "The order is now waiting for review. The system has read the details and checked them, but it does not decide on its own."

Open the order and point at:
- the **Demo: simulated extraction** badge (be explicit: in this mode the values come from the scenario we selected; with an API key a vision model reads the image),
- the extracted fields and the seven checks,
- the green box: *"Screenshot details match — payment receipt still requires staff verification."*

**1:45 – Staff approve** *(admin)*
> "A screenshot is easy to fake. So the rule is: staff check the receiving account, then confirm."

Tick **I verified that the transfer was received in the receiving account** and click **تأكيد الطلب**.

**2:00 – Customer confirmation** *(phone)*
Show **تم تأكيد طلبك بنجاح** ✅. In the admin, show the audit timeline and the *sent* notification record.

**2:15 – A bad case** *(choose one)*

- *Insufficient amount:* Demo panel → **٢. مبلغ أقل من العربون**. Place a second order, open its link, and send `02_amount_below_deposit.png`. The bot politely explains that 50 is less than the 100 deposit and asks for another screenshot. The order stays open.
- *Reused reference:* Demo panel → **٥. رقم عملية مستخدم قبل كده**. New order, send `05_reused_reference.png`. The dashboard flags *reference already used on order SM-…* from the database, and the order goes to a human. The customer is not accused.

**2:45 – Close**
> "Customers get instant instructions, staff get the details pre-checked, and a person still confirms the money arrived. The next step is connecting the real wallet notifications or a payment link, so the money itself is verified."

---

**If something goes wrong live**

- Bot silent → check the admin header badge and the terminal log. A failed customer message shows a **إعادة الإرسال** (retry) button on the order page.
- "Image already sent for another order" → that's the real duplicate-image check. Use Demo panel → *fresh variants*, or `python -m app.manage make-fixtures --fresh`.
- Forgot to pick a scenario → the proof goes to manual review with no extracted values (by design). Pick a scenario and ask staff to request a replacement.
