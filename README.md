# Scent Maison — Perfume Order Confirmation Assistant (Telegram demo)

**بالعربي، أول مرة على جهازك:** [START-HERE.md](START-HERE.md)

A local, presentation-ready demo of this journey:

> A customer orders perfume on a website → opens a Telegram bot → gets deposit instructions → uploads an InstaPay transfer screenshot → **the money is matched to the order, or a staff member verifies it** → the customer gets a Telegram confirmation.

Scent Maison is a fictional brand. Nothing here touches real money, banks or payment gateways. The InstaPay destination is fictional and labelled demo-only everywhere it appears.

**Screenshot analysis never proves payment.** The best automatic outcome is *"Screenshot details match — payment receipt still requires staff verification."* An order is confirmed by a staff member who ticks *"I verified that the transfer was received in the receiving account"*, or, with `AUTO_CONFIRM=true`, by a bank message for the same transfer (`app/settlement.py`).

---

**Bank messages from an iPhone.** A Shortcuts automation saves each incoming-transfer SMS as a text file in the owner's own iCloud Drive; with `BANK_SMS_FOLDER` set to that folder, `app/bank_inbox.py` reads it every 10 seconds, stores amount + reference + time, and deletes the file. Messages it cannot read go to `not-understood`. The computer opens no port for this. Anyone can text the same words from another number, so let the shortcut write the sender on the first line and set `BANK_SMS_SENDER`; other senders are then ignored (the Shortcuts sender filter does not keep a bank's name). `BANK_SMS_ACCOUNT` also limits messages to one account.

**One program, many shops.** Brand, products, prices, deposit, InstaPay accounts, FAQ and tone live in `clients/<name>/shop.toml`; each shop also has its own `.env`, database and bot. See [clients/README.md](clients/README.md). `luna-boutique` is a second fictional shop that shows this.

**Without a Mac.** An Android phone can send the bank's messages to a server instead: see [deploy/README.md](deploy/README.md).

## 1. Quick start

Requirements: Python 3.12 and a Telegram account. No paid service is required.

```bash
cd scent-maison-demo
```

```bash
python3.12 -m venv .venv && source .venv/bin/activate
```

```bash
pip install -r requirements.txt
```

```bash
cp .env.example .env
```

Edit `.env`: set `ADMIN_PASSWORD`, `SESSION_SECRET` and `TELEGRAM_BOT_TOKEN` (see §2). Then seed the demo data and start everything with **one command**:

```bash
python -m app.manage seed
```

```bash
python -m app
```

- Storefront: <http://127.0.0.1:8000/>
- Admin dashboard: <http://127.0.0.1:8000/admin> (password = `ADMIN_PASSWORD`)

`python -m app` starts the FastAPI web app **and** Telegram long polling in the same process. Press **Ctrl+C** for a clean shutdown: uvicorn stops serving, then Telegram polling stops and the bot session closes. No webhook, public URL or tunnel is needed.

Without a bot token the storefront and dashboard still work; the admin header shows *Telegram not enabled*, and customer messages are recorded as failed (with a retry button).

## 2. One-time Telegram setup (BotFather)

1. In Telegram, open **@BotFather** (check for the blue verified tick).
2. Send `/newbot`.
3. Enter a display name, e.g. `Scent Maison Demo`.
4. Enter a username ending in `bot`, e.g. `ScentMaisonDemo_bot`. It must be unique across Telegram.
5. BotFather replies with a token like `123456789:AA...`. Put it in `.env` as `TELEGRAM_BOT_TOKEN=...`. Treat it like a password: anyone with it controls the bot.
6. Optional: `/setdescription` and `/setuserpic` make the bot look polished.

**Bot username:** you don't have to configure it. At startup the app calls Telegram's `getMe` and reads the username from the token. If you set `TELEGRAM_BOT_USERNAME` and it doesn't match the token, the app logs a warning and uses the real one. The username appears in the deep link `https://t.me/<bot_username>?start=<token>`.

If a token leaks, send `/revoke` to @BotFather and update `.env`.

## 3. Demo controls

| What | Where |
|---|---|
| Pick the simulated-analysis scenario | Admin → **لوحة الديمو** (Demo panel) |
| Download synthetic screenshots | Demo panel, or `fixtures/screenshots/` |
| Seed fictional data | `python -m app.manage seed` or the Demo panel |
| Fresh fixture variants (new image hashes) | `python -m app.manage make-fixtures --fresh` or the Demo panel |
| Reset demo data | `python -m app.manage reset-demo` (asks you to type `RESET`), or the Demo panel (type `RESET`) |

Nothing is reset automatically on startup. Reset deletes only rows with `is_demo = 1` and the upload files those rows reference. It also clears the selected scenario.

### Simulation mode (default)

Simulation is the default and needs no AI key. The presenter **explicitly** selects one of five scenarios:

1. Matching transfer details
2. Amount below the required deposit
3. Wrong recipient
4. Unreadable screenshot
5. Reused transaction reference (matches a reference stored by the seed command, so the **normal database duplicate check** flags it)

In this mode the uploaded image is **not read**. The extracted values come from the selected scenario, and the admin UI shows a persistent **"Demo: simulated extraction"** badge plus a note on every proof. If no scenario is selected, the proof goes to manual review with no extracted values; nothing is invented.

Duplicate-image detection is always real: it compares SHA-256 hashes in the database. Sending the same fixture file for two different orders flags it. Use *fresh variants* to avoid that between runs.

### Optional real vision mode (Anthropic Claude)

```
ANALYSIS_MODE=anthropic
ANTHROPIC_API_KEY=sk-ant-...
VISION_MODEL=claude-opus-5-5
```

- Get a key at <https://console.anthropic.com/> → API keys. Keys are read only from `.env`; they never reach the browser or the logs.
- **Cost:** each screenshot is one API call, billed by Anthropic. One image is roughly 1–2K input tokens. At Claude Opus 5.5 list prices ($4 / $20 per million input / output tokens) that is a few US cents per screenshot, depending on the image size and the length of the reply. Check current pricing before a demo.
- Output is constrained to a JSON schema (`amount_egp`, `transfer_datetime`, `recipient`, `transaction_reference`, `readable`, `notes`). Missing or unreadable values are `null`. There is no confidence score.
- The system prompt treats screenshot text as untrusted data, never as instructions.
- Timeouts, connection errors, HTTP errors, invalid JSON, refusals and truncated output all mark the analysis as **failed**. The order then goes to manual review. The app **never** falls back to simulated values in this mode.
- Server-side refusal fallbacks are not enabled; a refusal simply goes to manual review.
- This mode is implemented and covered by mocked tests, but it has **not** been run against the live API.

## 4. How a proof is handled

```
customer photo ─► validate (size ≤ MAX_UPLOAD_MB, real JPEG/PNG/WEBP via Pillow)
               ─► SHA-256 ─► same order + same hash? → return the existing result, no new analysis
               ─► AWAITING_PROOF → PROCESSING_PROOF (atomic, conditional UPDATE)
               ─► store privately in data/uploads/<random>.ext
               ─► analyzer (simulation | local | anthropic) → extraction or failure
               ─► deterministic checks (one DB transaction):
                    readable · required fields · amount ≥ deposit · recipient match
                    date plausible (± CLOCK_TOLERANCE_MINUTES) · reference unused · image unused
               ─► route
```

| Result | Order goes to | Customer hears |
|---|---|---|
| All checks pass | `NEEDS_REVIEW` | "received, our team is verifying" |
| Missing / ambiguous values (incl. no timezone) | `NEEDS_REVIEW` | same |
| Reused reference or image | `NEEDS_REVIEW` (flagged) | same; no accusation |
| Analysis failed | `NEEDS_REVIEW` | same |
| Clear mismatch (amount low, wrong recipient, date before the order) | `AWAITING_PROOF` | the specific issue, polite, please resend |
| Unreadable | `AWAITING_PROOF` | "the image needs to be clearer" |
| 2nd failed attempt (`MAX_FAILED_ATTEMPTS`) | `NEEDS_REVIEW` + "needs contact" flag | "our customer-service team will contact you" |

Staff actions (all CSRF-protected, state-checked, audited):

- **Confirm payment**: requires the verification checkbox. `NEEDS_REVIEW → CONFIRMED`, then the Telegram confirmation.
- **Request a clearer/replacement screenshot**: requires a reason, which is sent to the customer. → `AWAITING_PROOF`.
- **Reject proof**: requires a reason. The proof is marked `REJECTED`; the order stays open (`AWAITING_PROOF`). Payment is not marked received.
- **Cancel order**: a separate action with its own confirmation checkbox. → `CANCELLED`.

A confirmed or cancelled order is never reopened by another upload.

### The chat assistant

Customers can write normally. `assistant.py` holds what may be done and enforces every limit; the brain only talks and picks tools.

- **Claude** (`ai_chat.py`, `CHAT_MODEL`, default `claude-opus-5-6`) answers when `ANTHROPIC_API_KEY` is set (`python -m app.manage set-ai-key`). Chat text and order facts are then sent to Anthropic. Server-side refusal fallbacks are on. Covered by tests with a fake network, **not yet run against the live API**.
- **A free local model** (`local_ai.py`, `LOCAL_AI_MODEL`, through [Ollama](https://ollama.com)) answers when there is no Claude key. No account or fees, and chats stay on the computer. It only picks an intent and writes a reply; a reply with a number the shop never gave is dropped. It needs a computer that is always on, with about 4 GB of free memory.
- **Built-in replies** (`rule_chat.py`) answer when neither is set, when the AI fails, and after `CHAT_DAILY_LIMIT`.
- Cancel, new address, new items and new orders are only *prepared*; they happen when the customer presses yes or types it. Once a screenshot was sent, cancelling and item changes go to staff.
- No tool can confirm a payment. A Claude reply that claims an unconfirmed payment, or names an account that is not the shop's, is dropped.

## 5. Architecture

One Python process, five small layers:

```
app/
  __main__.py      single startup command (uvicorn + lifespan)
  main.py          FastAPI app; lifespan starts/stops Telegram polling; log redaction
  shop.py          reads and checks clients/<name>/shop.toml
  assistant.py     what the chat assistant may do, with the limits; ai_chat.py (Claude), local_ai.py (Ollama), rule_chat.py (built-in)
  conversation.py  what the bot does with a message, for Telegram and WhatsApp alike
  bot.py           python-telegram-bot handlers (long polling), update de-duplication
  whatsapp.py      WhatsApp message shapes, Meta's limits and signature check
  whatsapp_chat.py WhatsApp receiving, sending and the texts Meta must approve
  whatsapp_setup.py  save / check / templates commands for connecting a shop's number
  web.py           storefront + admin routes (Jinja2, Arabic RTL)
  orders.py        order creation, Telegram binding, active-order selection, staff decisions
  proofs.py        proof intake pipeline (validate → hash → store → analyze → check → route)
  rules.py         deterministic, testable checks
  analysis/        ScreenshotAnalyzer interface: simulation.py (default), local_ocr.py (on-device, macOS), anthropic_vision.py (optional)
  notifier.py      every customer message is a delivery record (sent/failed, attempts, retry)
  states.py        order state machine; all transitions are conditional UPDATEs
  db.py            SQLite schema and helpers (money in integer piastres, UTC ISO timestamps)
  demo.py          synthetic fixtures, seed, scoped reset
  manage.py        CLI: seed / make-fixtures / reset-demo
```

**Data model (SQLite):** `orders`, `order_items`, `telegram_bindings` (PK = order_id, so one Telegram account per order), `telegram_customers` (the active-order selector), `payment_proofs` (`UNIQUE(order_id, sha256)`), `rule_checks`, `audit_events`, `notifications`, `processed_updates`, `demo_settings`.

**Design notes**

- *Deep link token:* 24 random bytes (`secrets.token_urlsafe`), 32 characters of `[A-Za-z0-9_-]`, which fits Telegram's 64-character start parameter. It contains no name, phone or order number. The web order page uses a second, separate token.
- *Binding:* the first `/start` binds the order to the Telegram user and chat. Repeating it from the same user just resends the summary. Another user gets a polite refusal and the attempt is audited.
- *Multiple orders:* a photo goes only to the customer's **explicitly selected** active order (set by `/start` or the "طلباتي" picker). Every acknowledgement names the order number. If the selected order isn't waiting for a proof but another one is, the bot asks the customer to choose instead of guessing.
- *Idempotency:* Telegram `update_id`s are recorded and duplicates dropped. Repeated staff clicks fail the conditional state check and send nothing. Notifications use dedupe keys.
- *Delivery:* order state is committed **before** any Telegram send. A failed send is recorded, flagged in the dashboard, and can be retried. Delivery is at-least-once on retry: if Telegram delivered a message but the response was lost, a retry can duplicate it. Exactly-once is not claimed.
- *Security (demo level):* secrets live in `.env`; the bot token is redacted from logs; admin uses a signed, `SameSite=Strict` session cookie plus per-session CSRF tokens; uploads are stored outside `static/` with random names and served only to a logged-in admin; image format is checked from the bytes, not the file name.
- *Time:* stored in UTC with an offset, displayed in Africa/Cairo.

## 6. Tests

```bash
python -m pytest -q
```

174 focused tests. Telegram is replaced by a fake transport and the vision provider by fake clients, so no network is used. They cover deposit validation, duplicate reference and image detection across orders, safe repeated upload, another user claiming a bound order, valid and invalid state transitions, confirmation requiring staff verification, failed notifications preserving order state (plus retry), vision failure routing to manual review, the bot handlers (deep-link start, duplicate updates, photo and image-document upload, unsupported files, active-order selection), admin auth, CSRF and the scoped reset.

### Always on, on a Mac

`python -m app.mac_service on --client SHOP` makes macOS itself run the shop: from login on, and again whenever it stops (about 20 seconds).
`off` undoes it, `status` tells. It adds one file, `~/Library/LaunchAgents/com.orderbot.SHOP.plist`. The Mac stays awake while plugged in with
the lid open; a closed lid, no internet or a logged-out user stop the shop until that ends. Log: `clients/SHOP/data/logs/shop.log`.

### n8n automation

Order intake by webhook, reminders, expiry and staff alerts run through n8n and `app/automation.py`. See [n8n/README.md](n8n/README.md).

## InstaPay request to pay (Kashier)

Set `KASHIER_MODE` in `.env` (see `.env.example`). Empty keeps the receipt-photo flow only.

1. The customer types their InstaPay address in the chat. The app (never the AI) sends a request for the deposit.
2. The customer approves it in their own app. Kashier posts a signed event to `/webhooks/kashier`.
3. The order is confirmed only if the signature, reference, amount, currency and approval code are all right.

- "SUCCESS" when *sending* a request means only that it was sent; it never confirms an order.
- An unclear answer is never sent again. The app asks Kashier every minute, and staff are told if there is still no result.
- A wrong amount, a second payment, a refund, or money for a cancelled order goes to staff.
- `simulation`: open `/demo/instapay` and play the customer. Nothing leaves the computer.
- `test` / `live`: put the MID, Payment API Key and Secret Key in `.env`, and register
  `https://<your domain>/webhooks/kashier` in the Kashier dashboard for `pay` and `refund`.
  Expose only that path to the internet, not `/admin`. A demo shop refuses `live`.

Not yet tried against Kashier itself: it needs an account. Check there first: whether InstaPay works in the test
environment, the unit of `validity` (sent as "30", as in their example), and which fields their InstaPay event signs.

## Comparing AI models

`tools/ai_test/` asks Muse Ember, GPT-6 Luna, Claude Haiku and Gemini Flash-Lite the same questions: 36 made-up receipts and 52 made-up Egyptian chats (`chats.json`), with the receipt reader's own rules and the local AI's form. It counts right, missing and wrong answers and works out a month's cost from the tokens really used.

```
python -m tools.ai_test.compare          # shows the plan, sends nothing
python -m tools.ai_test.compare --keys   # keys are kept in data/ai-test-keys.env, on this computer only
python -m tools.ai_test.compare --free   # this Mac's free photo reader
python -m tools.ai_test.compare --go     # costs money: at most about $0.50 per company (--limit)
```

`--go --real` also sends the photos in `data/real-receipts` to those companies. They show real people's names and numbers, so get their owner's yes first. The bot itself still speaks only to Claude or the local AI.

## Synthetic InstaPay dataset

`dataset/` has 285 made-up receipts (all marked DEMO), 217 bank messages and 15 card payments; `tools/make_dataset.py` recreates them. `python -m app.dataset` runs them through the live reader, rules and confirmation code in a temporary database and writes `dataset/results.csv`.

Last result: 284 of 285 decisions as expected, 0 orders wrongly confirmed, 271 of 271 references read correctly. The reader was tuned on images from this same generator, so this says little about real screenshots.

**Real screenshots:** on 20 real ones (kept in the git-ignored `data/real-receipts/`), amount, recipient and status were right on all 20. The reader was adjusted on these same 20, so new ones may still surprise it: `python -m app.try_receipts`. The normal "Approved Transaction" screen shows **no reference or date**; the bot asks once for the full receipt, then hands over to staff.

## 7. What is real and what is simulated

**Works for real:** the storefront and SQLite orders; Telegram deep links, binding and long polling; photo and image-document download; image validation, private storage and hashing; database duplicate detection; every deterministic rule; the state machine; the admin dashboard and staff decisions; Telegram notifications with failure records and retry; the audit log; seed and reset.

**Simulated:** the screenshot field extraction in the default mode (presenter-selected scenario), the InstaPay recipient (fictional), and the payment itself. No money moves, and the app has no way to see a bank or wallet account.

**Not verified in this build:** live Claude calls, for chat or vision (tested with mocks only).

## 8. Before production

- WhatsApp is built and tested against a pretend Meta, and off by default. It has not met a real number yet; see `deploy/README.md`.
- An ecommerce webhook (Shopify / WooCommerce / custom) to create orders, instead of the demo storefront.
- **Receiving-side verification:** match the wallet or bank SMS / notification / statement feed against amount + reference. This is the only real proof money arrived. A payment link with webhooks (Paymob, Fawry, …) is even better and removes screenshots entirely.
- Real staff accounts with roles and SSO, per-user audit, and rate limiting.
- PostgreSQL, object storage for proofs with a retention policy, encrypted backups.
- A job queue for analysis and notifications, reminders and order expiry.
- Hosting behind HTTPS, webhook mode for the bot, secrets manager, monitoring and alerts.
- Privacy review (customer data, screenshot retention, consent) and a shadow-mode rollout before any automation.

## When the screenshot and the bank message disagree

`app/matching.py` decides which incoming transfer pays for which order. The bank's message is the truth; the screenshot only helps to find the order.

| Case | What happens |
|---|---|
| Same reference, picture misread, incomplete, or "pending" | Confirmed, if the bank's amount covers the deposit |
| Bank received less than the deposit | Kept for the order; the customer is asked only for the rest |
| The rest, from the same payer | Added without a picture: any amount within `PART_PAYMENT_MINUTES` (5), the exact rest within 24 hours |
| Reference hidden (InstaPay's normal screen) | Exact amount and time, only if no other customer fits. Needs `MATCH_WITHOUT_REFERENCE=true`, like the next two |
| No picture, payer has the customer's own three names | Confirmed when the amount is exact |
| No picture, an amount only this order asked for | Confirmed. On by itself with `AUTO_CONFIRM` and `MATCH_WITHOUT_REFERENCE` (`UNIQUE_DEPOSIT=false` turns it off, and then about 1 unpaid order in 40 made-up days was confirmed by a stranger's transfer): open orders ask for 101, 102, 103... instead of 100, as a part of the total. `UNIQUE_DEPOSIT=piastres` asks for 100.11, 100.12... (81 amounts in every pound; try one real transfer with piastres first, wallets send whole pounds only) |
| No picture, the customer types the transfer's number | Confirmed when the bank reported exactly that number. After five wrong numbers only a picture helps |
| The bank writes a code of its own, or no number | A number on the picture is ignored; amount, time and name decide |
| Two customers or two transfers fit | The customer is asked for the reference, which they can type |
| Money arrived, no order could take it | After `WAIT_FOR_MONEY_MINUTES` staff get it in Telegram with one button per likely order |
| Photo or reference used before, or refused by staff | Always a person's decision |
| Order expired, then the money or the photo comes | Opens again within 7 days. An order cancelled by a person does not |
| "Returned" or "reversed" bank messages | Not a payment |

Staff who do not answer are reminded once after `STAFF_REMIND_MINUTES` (60), the customer is told once, and `POST /api/automation/digest` (n8n workflow 6, at 12:00 and 20:00) lists every open decision and the counted transfers to compare with the bank. Silence never confirms or cancels an order. If n8n is silent for five minutes the app runs the same checks itself.

`HEARTBEAT_URL` is called every minute while the bot is connected. Point it at a service such as healthchecks.io, which warns you when the calls stop; nothing inside a stopped app can.

A bank message that shows incoming money in unknown wording is moved to `not-understood`, and staff are told once a day. The parser knows the wording of Banque Misr (checked with a real message), and of the National Bank, CIB, Mashreq and Vodafone Cash as open-source projects show it (`tests/test_other_banks.py`). Ask every new shop for one real message, with the numbers hidden. A bank that writes neither a number nor a name needs `UNIQUE_DEPOSIT`.

A copy of the database is made daily in `data/backups` (14 days, same disk). `KEEP_PHOTOS_DAYS` deletes customers' photos after an order is finished (0, the default, keeps them).

In Arabic: `docs/business/payment-design-ar.html` explains the research and every case; `docs/business/shop-guide-ar.html` is the page to hand to a shop's staff.

`python tools/simulate_day.py 60 --piastres` runs made-up shop days through this code and lists every transfer that went to the wrong order. Run it after changing `matching.py` or `settlement.py`; `--unique`, `--codes` and `--no-names` try other settings and banks.

Not handled: refunds. A forged bank SMS is found only by comparing the summary with the bank account. `[payment] link` and `qr` in `shop.toml` hold the shop's own InstaPay link and QR picture; the link cannot carry an amount.
