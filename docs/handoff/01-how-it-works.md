# 1. What the project does

Shops in Egypt that sell on Instagram or a website ask for a deposit before they ship. The customer pays by InstaPay, sends a screenshot, and somebody at the shop compares it with the bank account. This project does that comparison.

![The parts of the system and how they talk to each other](architecture.svg)

## The journey of one order

1. The customer orders on the shop page (or an outside website sends the order in).
2. The page gives them a link to the shop's Telegram bot. The link carries a random code that ties the chat to that order.
3. The bot sends the order summary, the deposit and the shop's InstaPay account.
4. The customer pays in their own InstaPay app and sends the screenshot in the chat.
5. The app reads the amount, account, time and transfer number from the picture.
6. The bank sends the shop an SMS. The shop's phone forwards it to the app.
7. The app matches the SMS to the order. When they agree, the order is confirmed and the customer is told.
8. Anything unclear goes to the shop's staff in Telegram, with buttons.

**The rule behind everything:** a screenshot is never proof, because anybody can edit a picture. The bank's message is the proof. The picture only helps to find the order the money belongs to. Do not weaken this rule.

## The two halves: the app and n8n

| | The app (`python -m app`) | n8n |
|---|---|---|
| What it is | One Python program: web page, panel, bot, rules, database | A scheduler and a set of doors, with a visual editor |
| Decides | What is right: prices, matching, confirming, cancelling | When something runs |
| Keeps | Orders, photos, messages (SQLite) | Nothing about customers except its run history |
| If it stops | The shop is closed | The app notices after 5 minutes and does the timed work itself |

So the chat, the picture reading and the money matching are **not** in n8n. Look for them in `app/`.

## The six workflows

| Workflow | Starts | Calls in the app |
|---|---|---|
| 1 - New order | An outside website sends an order | `POST /api/automation/orders` |
| 2 - Reminders and expiry | Every 5 minutes | `/expiry`, then `/reminders` |
| 3 - Staff alerts | Every minute | `/staff-alerts` |
| 4 - Money received | A bank SMS or a card payment arrives | `/bank-sms`, `/card-payment` |
| 5 - Dataset check | You press Execute | `/dataset-check` |
| 6 - Twice a day summary | 12:00 and 20:00 Cairo time | `/digest` |

They are separate because they start at different times. One failing does not stop the others.

## States of an order

`AWAITING_CUSTOMER_START` → `AWAITING_PROOF` → `PROCESSING_PROOF` → `NEEDS_REVIEW` → `CONFIRMED`, or `CANCELLED`.

All changes go through `transition()` in `app/states.py`, which refuses a step that is not allowed.

## Where things are

| Folder or file | What is in it |
|---|---|
| `app/` | The program |
| `app/settlement.py` | Reads bank messages and confirms orders |
| `app/matching.py` | Decides which money belongs to which order |
| `app/conversation.py` | What the bot does with a message (Telegram and WhatsApp) |
| `app/analysis/` | The receipt readers |
| `app/automation.py` | The addresses n8n calls |
| `app/web.py`, `app/templates/` | Shop page and staff panel |
| `app/messages_ar.py` | The Arabic texts customers and staff see |
| `clients/<shop>/shop.toml` | One shop: name, products, prices, deposit, account, questions |
| `n8n/` | The workflows, and `build.py` which makes and installs them |
| `deploy/`, `tools/server.py` | Running shops on a Linux server |
| `tests/` | The automatic checks |
| `dataset/` | 285 made-up receipts and their bank messages |
| `docs/business/` | Research, plans and the page for shop staff (partly Arabic). Prices are not kept here |
| `docs/REFERENCE.md` | Every rule and special case in detail |

## Real, practice, and not tried yet

| | State |
|---|---|
| Shop page, panel, Telegram bot, matching, reminders | Working. One small shop runs on the owner's Mac |
| Reading real InstaPay screenshots | 20 of 20 right, on the same 20 pictures used to adjust the reader, so expect surprises |
| Bank SMS wording | Checked with a real Banque Misr message. NBE, CIB, Mashreq and Vodafone Cash only from public examples |
| Setup on Windows and Ubuntu | Tried on clean machines at GitHub: setup, tests, starting the app. Not on somebody's own PC |
| n8n from nothing | Tried on clean Ubuntu, on a computer and on a practice server. On Windows with Docker Desktop: not yet |
| Moving a shop to a server | Rehearsed on clean Ubuntu 24.04 machines, with n8n and a backup. Not yet on a rented server with a real domain |
| WhatsApp | Built and tested against a pretend Meta. Never connected to a real number |
| iPhone or Android sending SMS to a server | Built and tested with made-up requests. Not with a real phone |
| Claude for chat or pictures | Built and tested with a pretend API. Not run live |
| Google Sheet | Built and tested with a pretend sheet. Not connected to a real one |
| Refunds | Not handled. A person does them |
