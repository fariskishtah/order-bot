# order-bot

Confirms shop orders in Egypt when the InstaPay deposit really arrives. The customer orders, gets a Telegram (or WhatsApp) chat, pays by InstaPay and sends the screenshot. The bank's SMS is matched to the order, the order is confirmed, and staff only see the unclear cases.

![The parts of the system](docs/handoff/architecture.svg)

- **The app** (`app/`, Python 3.12): shop page, staff panel, bot, rules, database.
- **n8n** (`n8n/`): six workflows that decide when things run.
- **One program, many shops**: each shop is a folder in `clients/`.

**عربي:** [START-HERE.md](START-HERE.md) · **Using Codex?** It reads [AGENTS.md](AGENTS.md) by itself; ready prompts are in [CODEX-PROMPTS.md](docs/handoff/CODEX-PROMPTS.md).

## Run it on Windows

In PowerShell, one line at a time. Close and reopen PowerShell after the three installs.

```powershell
winget install --id Git.Git -e
winget install --id GitHub.cli -e
winget install --id Python.Python.3.12 -e
```

```powershell
gh auth login
gh repo clone fariskishtah/order-bot
cd order-bot
py -3.12 tools\first_setup.py
.venv\Scripts\python -m app.manage set-token
.venv\Scripts\python -m app
```

`set-token` asks for the token of **your own** test bot from @BotFather. Every step explained: [docs/handoff/02-windows.md](docs/handoff/02-windows.md)

## Run it on Ubuntu

```bash
sudo apt update && sudo apt install -y git gh python3.12-venv
gh auth login
gh repo clone fariskishtah/order-bot
cd order-bot
python3.12 tools/first_setup.py
.venv/bin/python -m app.manage set-token
.venv/bin/python -m app
```

Every step explained, and what to do on an Ubuntu without Python 3.12: [docs/handoff/03-ubuntu.md](docs/handoff/03-ubuntu.md)

Then open the shop at <http://127.0.0.1:8000> and the panel at <http://127.0.0.1:8000/admin>. The panel's password is `ADMIN_PASSWORD` in `.env`.

## n8n and the workflows

Needs Docker. On Windows:

```powershell
docker compose -f n8n/compose.yaml up -d
.venv\Scripts\python n8n\build.py --install
```

On Ubuntu:

```bash
docker compose -f n8n/compose.yaml -f n8n/compose.linux.yaml up -d
.venv/bin/python n8n/build.py --install
```

Open <http://localhost:5678>. With the app running, `tools/try_n8n.py` tells whether they reach each other. More: [docs/handoff/04-n8n.md](docs/handoff/04-n8n.md)

## On a VPS

Ubuntu 24.04, sent from your own computer with one command, with n8n if you want it: [docs/handoff/05-vps.md](docs/handoff/05-vps.md)

## The guide

| | |
|---|---|
| 1 | [How it works](docs/handoff/01-how-it-works.md) |
| 2 | [Windows](docs/handoff/02-windows.md) |
| 3 | [Ubuntu](docs/handoff/03-ubuntu.md) |
| 4 | [n8n and the workflows](docs/handoff/04-n8n.md) |
| 5 | [VPS](docs/handoff/05-vps.md) |
| 6 | [Bank SMS from a phone, and WhatsApp](docs/handoff/06-phone-and-whatsapp.md) |
| 7 | [Mac parts and their replacements](docs/handoff/07-mac-parts.md) |
| 8 | [Working together, problems, what is left](docs/handoff/08-working-together.md) |

Everything in one file: [order-bot-guide.pdf](docs/handoff/order-bot-guide.pdf). Every rule in detail: [docs/REFERENCE.md](docs/REFERENCE.md). Adding a shop, in Arabic: [clients/README.md](clients/README.md).

## Two rules

1. A screenshot never proves a payment. Only the bank's message, or a person, does.
2. `.env` files, `data` folders and real shops' details never go to GitHub.
