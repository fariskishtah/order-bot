# 8. Working together, and when something breaks

## Your rights on GitHub

**The repository is public: everybody on the internet can read what you push, at once and for good.** Anyone can download it, but only invited people can change it here. So send the owner your GitHub username and accept the invitation that comes by email.

As a collaborator you can read and change everything: code, branches, pull requests, issues. Only the owner can delete the repository or invite people. Change what you like. Git keeps every earlier version.

## A normal change

Once, on each computer, install GitHub's tool and sign in (Windows: `winget install --id GitHub.cli -e`, Ubuntu: `sudo apt install -y gh`):

```bash
gh auth login
gh auth setup-git
```

Then for every change:

```bash
git switch main
git pull
git switch -c my-change
```

Work, then run the tests, then:

```bash
git add -A
git commit -m "What changed and why"
git push -u origin my-change
gh pr create --fill
```

On every pull request GitHub installs the project on a clean Windows and a clean Ubuntu, runs all tests, and rehearses a server move. Merge when it is green. Small text changes can go straight to `main`.

The checks are free because the repository is public. Their logs are public too, so never print a secret in them.

## Never upload

| What | Why |
|---|---|
| `.env`, `clients/*/.env` | Bot tokens, passwords, keys |
| `data/`, `clients/*/data/` | Customers' names, phones, receipts |
| A real shop's `shop.toml` with a private number | Make the shop's folder ignored in `.gitignore`, like `payment-test` |

`.gitignore` already blocks the first two. If a secret does get uploaded, deleting the file is not enough. **Change the secret** (`/revoke` in BotFather, new keys in `.env`).

## Settings you will use most

All of them, with explanations, are in `.env.example`.

| Setting | Meaning |
|---|---|
| `TELEGRAM_BOT_TOKEN` | The bot. Write it with `set-token` |
| `STAFF_CHAT_ID` | Who gets staff alerts. From `/myid` |
| `ADMIN_PASSWORD` | The panel's password. 12 or more characters on a server |
| `ANALYSIS_MODE` | `simulation` (practice), `local` (free reader), `anthropic` (paid) |
| `AUTO_CONFIRM` | `true` = confirm when the bank's SMS matches |
| `MATCH_WITHOUT_REFERENCE` | `true` = exact amount and time may decide, when nobody else fits |
| `UNIQUE_DEPOSIT` | Each open order asks for a slightly different deposit, so the amount alone tells who paid. Empty = on when the two above are on |
| `BANK_SMS_SENDER`, `BANK_SMS_ACCOUNT` | Only messages from this sender, about this account |
| `REMINDER_MINUTES`, `EXPIRY_HOURS` | When to remind, when to cancel |
| `SERVER_N8N` | `on` = n8n runs on the server too |

After every change in `.env`, start the app again.

## Commands

| Command (`python` = the one in `.venv`) | What it does |
|---|---|
| `python -m app` / `--client SHOP` | Start |
| `python -m app.manage seed` / `reset-demo` | Add or remove demo orders |
| `python -m app.manage new-client SHOP` | A new shop |
| `python -m app.manage check-client SHOP` | Find mistakes in `shop.toml` |
| `python -m app.dataset` | Measure the receipt reader |
| `python tools/simulate_day.py 60` | 60 made-up shop days through the matching rules. Run it after changing `matching.py` or `settlement.py` |
| `python n8n/build.py --install` | Build and install the workflows |
| `python tools/try_n8n.py` | Is n8n connected? |
| `python -m tools.server ...` | Everything about the server |

## When something breaks

| You see | Do this |
|---|---|
| `py` or `git` is not recognized | Close PowerShell and open it again. If it still fails, install again |
| `This project uses Python 3.12` | Run the setup with `py -3.12`, not `python` |
| `Permission denied` or `403` on `git push` | Accept the invitation from GitHub's email, then `gh auth login` and `gh auth setup-git` |
| `Conflict: terminated by other getUpdates` | The same bot runs somewhere else. Stop the other one, or use your own bot |
| The bot does not answer | Is the app running? Does the panel say Telegram is connected? Run `set-token` again |
| Port 8000 is busy | Write `PORT=8010` in `.env`, start again, and run `n8n/build.py --install` again |
| `ANALYSIS_MODE=local needs the free receipt reader` | Install Tesseract and run the setup with `--reader`, or use `simulation` |
| `docker` not found, or cannot connect | Start Docker Desktop. On Ubuntu log out and in after joining the `docker` group |
| n8n: `ECONNREFUSED` or `getaddrinfo host.docker.internal` | The app is not running, or on Ubuntu n8n was started without `compose.linux.yaml` |
| n8n: `401` | The keys differ. Run `n8n/build.py --install` again |
| n8n: webhook `404` | The workflow is not published, or the address has `/webhook-test/` in it |
| `The server refused this step` | Read the lines above it. Test `ssh root@ADDRESS` first |
| The site has no https | The name does not point to the server yet, or ports 80 and 443 are closed. `ssh root@ADDRESS docker logs proxy-caddy-1` |
| Money arrived, order not confirmed | Is `AUTO_CONFIRM=true`? Is `BANK_SMS_SENDER` exactly right? Look for a staff alert |
| Arabic looks like `????` | Use Windows Terminal, and edit files as UTF-8 |

## What is left to do

In the order that brings a paying shop closest:

1. Rent or prepare the VPS and run one practice shop on it with n8n (chapter 5).
2. Send one real bank SMS from a real phone to the server (chapter 6A).
3. Ask the first shop which bank it uses and get one message with the numbers hidden.
4. Pay one real 5 EGP order from start to end on the server.
5. Connect WhatsApp with Meta's test number (chapter 6B), then with the shop's number.
6. Improve the reading of Arabic receipt screens (chapter 7).
7. Connect one real Google Sheet (panel > **شيت الطلبات**).
8. Back up the server by a schedule, not by hand.

Later: one reply to several messages in a row, voice notes, staff accounts with separate passwords, and refunds.
