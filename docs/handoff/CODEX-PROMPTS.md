# Prompts for Codex

Open Codex **in the project folder** (`order-bot`). It reads `AGENTS.md` there by itself, which holds the rules of this project. Copy one prompt at a time.

Never paste a bot token, password, API key, real SMS or customer data into a chat. Tell Codex to give you the command and type the secret yourself in the terminal.

## 1. Set it up and run it

```text
Read AGENTS.md and README.md, then the setup chapter for my system:
docs/handoff/02-windows.md or 03-ubuntu.md. Check which tools are missing, then set the
project up step by step and explain each step in one sentence. When a step needs a secret
(the bot token), stop and give me the exact command to run myself. Finish by running the
full test suite and starting the app. Show me the real output, and tell me what did not
work.
```

## 2. Install n8n and the workflows

```text
Follow docs/handoff/04-n8n.md. Check that Docker runs, start n8n with the compose files
for my system, wait until I say the owner account is created, install the workflows with
n8n/build.py --install, start the app and run tools/try_n8n.py. All three lines must say
ok. If one fails, find the cause before changing code.
```

## 3. Explain the project to me

```text
Explain this project to me from the code, not only from the docs. Follow one order from
the shop page to the confirmation: name the file and function at each step, and say what
n8n does and what the app does. Then show me which code decides that an order is paid, and
what stops a wrong confirmation.
```

## 4. Connect my VPS

```text
I have a VPS with Ubuntu and SSH key access. Read docs/handoff/05-vps.md and every file in
deploy/. First only look: Ubuntu version, memory, disk, what is running, and who uses
ports 80 and 443. Change nothing yet. Then tell me whether the server is empty enough for
deploy/setup-server.sh. If it already runs websites, propose how to fit the shop behind
the existing web server, and wait for my yes before you change anything. After my yes,
move a practice shop there with n8n (SERVER_N8N=on), and check it with tools/try_n8n.py
through the SSH tunnel.
```

## 5. Replace the Mac parts

```text
Read docs/handoff/07-mac-parts.md and app/analysis/. I am on Windows, and the server is
Ubuntu. Set up the free reader here (Tesseract with Arabic, then first_setup.py --reader),
run python -m app.dataset, and show me correct_decisions, wrongly_confirmed and
references_read. Then find which Arabic screens lose the amount, and propose the smallest
improvement. wrongly_confirmed must stay 0.
```

## 6. Connect the bank's SMS

```text
Read chapter A of docs/handoff/06-phone-and-whatsapp.md, app/phone_bank.py and
app/settlement.py. Help me connect my phone to my practice shop on the server. Check
/phone/check first, then a made-up message, then a real one. I will not paste real
messages. If the wording is not understood, I give you the message with the numbers and
names replaced.
```

## 7. Connect WhatsApp

```text
Read chapter B of docs/handoff/06-phone-and-whatsapp.md, app/whatsapp.py,
app/whatsapp_chat.py and app/whatsapp_setup.py. This has never run against the real Meta
API, so check Meta's current documentation before you trust a version or a price. Guide me
one step at a time with Meta's test number. I do the sign-ins and type the secrets in the
terminal. Use whatsapp_setup check after each step to see what is missing.
```

## 8. Change something

```text
I want to change: <describe it in your words>. Find where it is decided, and write a test
that fails first. Make the smallest change, run the full test suite, and if matching.py or
settlement.py changed, also run tools/simulate_day.py 60. Work on a new branch and open a
pull request that says what changed, what you tested, and what you did not.
```
