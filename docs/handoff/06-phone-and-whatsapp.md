# 6. Connect a phone number

Two different things are called "connecting the number":

| | What it does | Needed? |
|---|---|---|
| **A. The bank's SMS** | The phone that gets the bank's messages passes them to the server, so orders confirm by themselves | Yes, for automatic confirmation |
| **B. WhatsApp** | Customers chat on the shop's WhatsApp number in place of Telegram | Optional |

Both need the server with https from chapter 5.

## A. The bank's SMS

First ask the shop: **which bank, and does an SMS come for every incoming InstaPay transfer?** Get one real message with the numbers hidden, and check that the program understands its wording (below). No SMS means no automatic confirmation.

You need two values from the shop's `.env` on your computer: `BANK_SMS_SENDER`, which you wrote, and `BANK_PHONE_KEY`, which `send --first` made. Treat the key like a password: whoever has it can report money.

### Check the key

```bash
curl -H "X-Phone-Key: THE_KEY" https://shop.example.com/phone/check
```

It answers `{"result":"ok"}`. In PowerShell write `curl.exe` in place of `curl`.

### iPhone

1. Open **Shortcuts > Automation > New > Message**.
2. **Message Contains**: a word that is in every transfer message of that bank. Leave the sender empty, because Shortcuts does not keep a bank's name; the server checks the sender.
3. Choose **Run Immediately**.
4. Add the action **Get Contents of URL**:
   - Address: `https://shop.example.com/phone/bank-sms`
   - Method: `POST`
   - Header: `X-Phone-Key` = the key
   - Body: JSON, with two text fields: `from` = the message's **Sender**, `text` = the message's **Content**

If the iPhone was offline when the SMS came, it does not try again. Staff confirm that order by hand.

### Android

Use the open-source app [SMS to URL Forwarder](https://github.com/bogkonstantin/android_income_sms_gateway_webhook), from F-Droid or its GitHub page.

- Sender: the bank's name exactly as shown. Address: the same as above.
- Keep its default message template. Turn on **HMAC-SHA-256 signing** with the key, and storing of failed messages.
- Turn battery optimisation off for it, allow auto-start, and keep the phone charged and online.
- Android 15 and later: allow "restricted settings" for the app first.

### Try it with a made-up message

Only on a shop with `demo = true`. Order 1 item, open the bot, press Start, then:

```bash
curl -X POST https://shop.example.com/phone/bank-sms -H "X-Phone-Key: THE_KEY" -H "Content-Type: application/json" -d '{"from":"BANK_SMS_SENDER value","text":"تم استلام تحويل لحظي بمبلغ 100.00 جم من DEMO CUSTOMER رقم مرجعي 881873567156 بتاريخ 24/12/2026 00:35"}'
```

Change the amount to the order's deposit and the date to now. Windows terminals can damage Arabic text, so on Windows run this inside the server or from Ubuntu.

### A bank whose message is not understood

Staff get a warning in Telegram. Then: hide the numbers in one real message, add it as a test beside the others in `tests/test_other_banks.py`, and adjust `parse_bank_sms` in `app/settlement.py` until it passes.

## B. WhatsApp

The code is ready but has never met a real number. Expect to fix small things. The person who owns the shop's Meta account does every sign-in and types every secret.

### Before you start

- A number that is **not** used in any WhatsApp app. Meta's free test number is best for a first try; it can write to 5 listed phones only.
- A Meta business portfolio, and a payment card for real use. Meta charges per delivered message, so read [its price page](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing) first.
- The privacy page of the shop: `https://shop.example.com/privacy`

### In Meta

1. On developers.facebook.com create an app for WhatsApp, inside the business portfolio.
2. In Business settings create a **System user** (Admin). Give it full control of the app, the WhatsApp account, and the Messaging account.
3. Make a token that never expires, with `whatsapp_business_messaging` and `whatsapp_business_management`.
4. Add and verify the number.

### On your computer

```bash
.venv/bin/python -m app.whatsapp_setup --client my-shop save
.venv/bin/python -m app.whatsapp_setup --client my-shop test
.venv/bin/python -m tools.server settings my-shop --to root@ADDRESS --host shop.example.com
.venv/bin/python -m app.whatsapp_setup --client my-shop connect --host shop.example.com
```

`save` asks for Meta's values. `test` connects WhatsApp while customers still get Telegram. `connect` registers the number and gives Meta our address. The questions are in Arabic; type `نعم` for yes.

Then publish the app in Meta. An unpublished app receives only test messages from Meta's own page.

### Find what is missing

```bash
.venv/bin/python -m app.whatsapp_setup --client my-shop check --host shop.example.com
```

### Try, then open it

1. Open an order page and add `?whatsapp` to its address. Do one whole order with a real 5 EGP transfer.
2. Send the five texts to Meta for approval. They are needed 24 hours after a customer's last message: `... whatsapp_setup --client my-shop templates`
3. Switch it on for everybody with `... whatsapp_setup --client my-shop on`, then the `settings` command again.

Do not add n8n's own WhatsApp Trigger to the same Meta app. It takes over the address, and our app stops getting messages.
