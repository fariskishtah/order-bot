# n8n workflows

n8n decides when things run. The app (`python -m app`) keeps orders, rules and messages.
An order is confirmed when the bank's SMS matches the customer's screenshot (`AUTO_CONFIRM=true`), when the card gateway reports a payment, or by staff in the dashboard. A screenshot alone never confirms anything.

| Workflow | When | What it does |
|---|---|---|
| 1 - New order | The website POSTs an order | Registers it once and returns the customer's Telegram link |
| 2 - Reminders and expiry | Every 5 minutes | Reminds once after `REMINDER_MINUTES`, cancels after `EXPIRY_HOURS` |
| 3 - Staff alerts | Every minute | Tells staff about screenshots to review, and about good-looking ones whose money was not reported within `WAIT_FOR_MONEY_MINUTES` |
| 4 - Money received | A bank SMS or card payment arrives | Matches it to an order and confirms it |
| 6 - Twice a day summary | 12:00 and 20:00 | Sends staff what sold, the counted transfers to compare with the bank, and every open decision with buttons |
| 5 - Dataset check | You press Execute | Runs the 285 synthetic receipts through the live AI reader and rules |

An order that ever received a screenshot is never cancelled automatically. Staff are asked to call instead, because the customer may have paid.
Orders created before automation was first used are left alone. While the bot is not connected, workflows 2 and 3 do nothing.

## Setup

Step by step from nothing, on Windows, Ubuntu or a server: [docs/handoff/04-n8n.md](../docs/handoff/04-n8n.md). In short, with n8n running:

1. Create a bot with @BotFather and put its token in `.env` as `TELEGRAM_BOT_TOKEN`.
2. Start the app: `python -m app` (n8n expects it on port 8000).
3. Send `/myid` to the bot from the staff account or group, put the number in `.env` as `STAFF_CHAT_ID`, and restart the app.

Every call is tried three times. If n8n stops for five minutes, the app does the work of workflows 2, 3 and 6 itself and tells staff.

Two shops with the same key and port share one set of scheduled workflows. Do not publish both sets, or each job runs twice.

If the app is not running, workflows 2, 3 and 6 show failed executions in n8n until it is back.

## Order format

`POST http://localhost:5678/webhook/scent-maison/new-order` with header `X-Webhook-Key: <N8N_WEBHOOK_KEY from .env>`

```json
{
  "external_id": "web-1001",
  "name": "عميل تجريبي",
  "phone": "01012345678",
  "address": "عنوان تجريبي، القاهرة",
  "items": [{ "sku": "SM-OUD-100", "quantity": 1 }]
}
```

`external_id` is the website's own order id. Sending the same one again returns the first order.
A rejected order returns HTTP 502 with the reason in `detail`.

## Money received

Both use the same `X-Webhook-Key` header.

- `POST /webhook/scent-maison/bank-sms` with `{"text": "<the whole SMS>"}`. Send it from an SMS-forwarding app on the phone that gets the bank's messages.
- `POST /webhook/scent-maison/card-payment` with `{"order_number", "gateway_reference", "amount_egp", "status": "paid"}`.

An order is confirmed only if the reference is the same, the amount covers the deposit, the money came after the order, and the transfer was not used before.

**Before real use:** `parse_bank_sms` in `app/settlement.py` was written for made-up messages; adjust it to your bank's real wording. A phone or gateway cannot reach `localhost`, so n8n needs hosting or a tunnel. A real card gateway also needs its own signature check.

## Changing the workflows

`python n8n/build.py --install` rebuilds the JSON files and imports them again, **overwriting edits made in the n8n editor**.
Workflows 1 to 4 and 6 are published again by the same command. Run it too after changing either key in `.env`.
