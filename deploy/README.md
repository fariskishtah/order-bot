# Running shops on a server (no Mac)

Step by step for the first time: [docs/handoff/05-vps.md](../docs/handoff/05-vps.md). This page has the reasons, prices and details.

One small Linux server runs every shop. Telegram uses long polling and orders are in SQLite on the server's disk, so the
app must stay running: hosts that sleep or run code only per request (Vercel, Render free) do not fit without a rewrite.

About 400 MB of memory per shop once it has read a picture (the free reader), under 100 MB before that.

| Host (checked 2026-12-23) | Price | Note |
|---|---|---|
| Oracle Cloud Always Free, Arm A1 | 0 | 2 OCPU, 12 GB, 200 GB disk, in the home region only. Needs a credit card, or a debit card that works like one; no prepaid, virtual or PIN-only cards. No support, no guarantee |
| Google Cloud e2-micro (US regions) | 0 + possible charge for the public IP address | 1 GB memory: too tight for the free reader |
| Mrfqy (Egypt), Economy 2 GB / 4 GB | EGP 299 / EGP 395 a month, paid by the month | 2 processors. Terms name InstaPay and Vodafone Cash. Servers in Europe and the US; young company (2024), no independent reviews found |
| LOOKSERV (Egypt), Linux 1 | EGP 425 a month, no set-up fee | 2 processors, 2 GB, 40 GB. No bank card needed: InstaPay, Fawry, Vodafone Cash. No independent reviews found: pay by the month. Choose Ubuntu 24.04 |
| Hostinger (Egypt store), KVM 1 | One month: EGP 529 (603 with tax), then EGP 879 a month before tax. EGP 319 only with 24 months paid at once (EGP 7,656) | 1 processor, 4 GB. Takes Fawry |
| Hetzner | from EUR 5.49 a month + tax and IP address | paid, for all shops together |

Oracle's own rules: a free server counts as idle, and may be taken back, when over 7 days its processor, its network and its memory
are all under 20%. So make it only as large as needed (2 OCPU and 4 GB: the shops then use more than a fifth of the memory).
"Out of host capacity" means no free machines at the moment: try another availability domain, or later. The home region cannot be changed.
Keep backups elsewhere (`backup` below).

## Set up
1. Create the server: Ubuntu 24.04, shape VM.Standard.A1.Flex, with your public ssh key. In its network's security list open TCP ports 80 and 443
   to everyone, and keep 22. Point a host name at its address.
   Where the company gives a root password in place of a key: `ssh-copy-id root@ADDRESS` first, and use `root` in place of `ubuntu` below.
2. On the Mac: `scp deploy/setup-server.sh ubuntu@ADDRESS:` then `ssh ubuntu@ADDRESS sudo bash setup-server.sh`. It installs Docker, turns
   password logins off, turns security updates on (restart at 02:00 UTC when one needs it) and adds swap.
3. Stop the shop on the Mac: a bot can run in one place at a time. Then, from the project folder:
   `python -m tools.server send SHOP --first --to ubuntu@ADDRESS --host HOSTNAME`
   It makes `BANK_PHONE_KEY` if there is none, sends the code, the settings and a checked copy of the orders, builds, and waits for the shop.
4. Later versions: the same command without `--first`. Orders and settings on the server stay as they are.
5. Copies of the orders: `python -m tools.server backup SHOP --to ubuntu@ADDRESS` keeps the last 30 in `clients/SHOP/data/server-backups`.
   To put one back (rehearsed): on the server `cd /opt/shops && bash deploy/on-server.sh stop SHOP`, move `/opt/shop-data/SHOP` aside, make it
   again with `sudo install -d -m 700`, unpack the copy into it with `sudo tar -xzf`, then step 4.

On the server the free picture reader is `app/analysis/server_ocr.py`, n8n is off by default (`N8N=off`: the app does the reminders,
alerts and digests itself; `SERVER_N8N=on` in the shop's `.env` and `n8n/build.py --server` add it), and without `ANTHROPIC_API_KEY` the bot answers from its built-in rules (the Mac's Gemma does not go along).
Reader scores on 2026-12-23, with nothing misread: amount, number and status right on all 20 real receipts (English screens). On 26 made-up
Arabic screens the status was found on 23, the date on 14, the amount on 10; the rest were left empty, and the bank's message decides.

After 10 wrong passwords the panel's login closes for 15 minutes, for everybody.

## The shop's iPhone
Shortcuts > Automation > Message, "Message Contains" a word that every transfer message of the bank has (the sender filter does not keep a
bank's name; the server checks the sender itself), "Run Immediately". Action "Get Contents of URL": `https://HOSTNAME/phone/bank-sms`, method POST,
header `X-Phone-Key` = `BANK_PHONE_KEY`, JSON body with `from` (the sender) and `text` (the message). The same address ending in
`/phone/check` (method GET, same header) answers `ok` when the key is right. An iPhone does not send again when it was offline: confirm such an
order by hand.

## The shop's Android phone
The phone whose number gets the bank's messages, always charged and online, with
[SMS to URL Forwarder](https://github.com/bogkonstantin/android_income_sms_gateway_webhook) (open source; F-Droid or GitHub, not on Google Play).
- Sender: the bank's name exactly as it appears. Address: `https://<host name>/phone/bank-sms`
- Keep the default message template (its `receivedStamp` tells two messages apart at banks that write no transfer number). Turn on HMAC-SHA-256
  signing with `BANK_PHONE_KEY`, and storing of failed messages.
- Settings > Heartbeat: a second check at the outside monitor (see `HEARTBEAT_URL` below), so you hear that the phone is off before a customer does.
- Leave "ignore SSL errors" off. Turn off battery optimisation for the app, and allow auto-start (Xiaomi, Oppo and Honor stop
  background apps by themselves). Forwarders [have been reported](https://gitlab.com/pierreduchemin/smsforward/-/issues/49) to stop
  after a few days even then, so restart the phone weekly and take the "bank messages stopped" alert seriously.
- Android 15 and later: apps from outside Google Play need "Allow restricted settings" before they can read SMS.

The server answers 401 to a wrong key, ignores other senders and accounts, and counts a repeated message once.
A forged sender name can still get through SMS itself, so check the account before handing over large orders.

## WhatsApp
Off by default. It needs this server, because Meta sends messages to an https address. The shop's owner does every sign-in and types every secret.
1. In Meta: an app with the WhatsApp use case, a system user that owns the app and both the WhatsApp and Messaging accounts, a token that
   never expires (`whatsapp_business_messaging`, `whatsapp_business_management`), and a number that is on no WhatsApp app, verified and registered.
2. On the Mac: `python -m app.whatsapp_setup --client <shop> save`. Copy the `WA_` lines to `clients/<shop>/.env` on the server. Add `WHATSAPP=test` and start again. Customers still get Telegram.
3. In Meta: callback address `https://<host name>/whatsapp/webhook`, the word in `WA_VERIFY_TOKEN`, field `messages`. Then
   `POST /WABA_ID/subscribed_apps`, publish the app, add a payment card.
4. `python -m app.whatsapp_setup templates` submits the five texts used after 24 hours of silence. `check` names whatever is missing.
5. Open an order page with `?whatsapp` at the end and pay a real 5 EGP. Then `WHATSAPP=on`.

Staff alerts stay on Telegram. An order that began on Telegram stays there. Each customer message is saved before Meta gets its answer, and
its text is erased from the inbox once handled (the conversation log keeps it, as on Telegram).

## Order sheet and the day's file
The panel's page "شيت الطلبات" has the steps for the shop's own Google Sheet (a small script the owner pastes and deploys; no Google Cloud project).
A new or changed order reaches the sheet within a minute; when Google does not answer, it is sent again later and staff are told after 30 minutes.
Each night after 00:00 Cairo the Excel file of the finished day goes to `STAFF_CHAT_ID` on Telegram. It can also be downloaded from the same page.

## Watching it
- `HEARTBEAT_URL`: an address from an outside monitor (for example healthchecks.io). It is called every minute; the monitor warns you when the
  server or the bot stops.
- Staff are told in Telegram when two customers sent good pictures and the bank has been silent since, when a bank message cannot be read, and
  when n8n stops.
- `/opt/shop-data/SHOP/backups` holds one copy a day for 14 days. A lost server takes it along, so also run the backup command.
- To restore: stop the app, copy a backup over `data/shop.sqlite3` (delete `shop.sqlite3-wal` and `shop.sqlite3-shm` beside it), start it again.

## Not done yet
Tried on a practice Ubuntu machine only: not yet on a real server, nor with a real Android phone, the iPhone sending to a server, or a real
WhatsApp number. The backup command is run by hand.
