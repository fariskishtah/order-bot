# 3. Run it on Ubuntu

For an Ubuntu computer you work on. To run a shop on a VPS, go to chapter 5; it installs everything there by itself.

## Step 1: Install the tools

Ubuntu 24.04 comes with Python 3.12:

```bash
sudo apt update
sudo apt install -y git gh python3.12-venv
python3.12 --version
```

On another Ubuntu version, `python3.12` may be missing. This gets it without touching the system's own Python:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.local/bin/env
uv python install 3.12
```

## Step 2: Get the project and prepare it

Accept the GitHub invitation from your email first.

```bash
gh auth login
gh repo clone fariskishtah/order-bot
cd order-bot
python3.12 tools/first_setup.py
```

If you installed Python with `uv`, the last line is `uv run --no-project --python 3.12 python tools/first_setup.py`.

## Step 3: Make your own test bot

Create a bot with **@BotFather** (`/newbot`), copy its token, then:

```bash
.venv/bin/python -m app.manage set-token
```

## Step 4: Start

```bash
.venv/bin/python -m app
```

Shop: <http://127.0.0.1:8000>. Panel: <http://127.0.0.1:8000/admin>, password `ADMIN_PASSWORD` in `.env`. Stop with `Ctrl+C`.

Send `/myid` to the bot, write the number in `.env` as `STAFF_CHAT_ID=`, and start again to get staff alerts.

## Step 5: Real picture reading (optional)

```bash
sudo apt install -y tesseract-ocr tesseract-ocr-ara
python3.12 tools/first_setup.py --reader
```

Set `ANALYSIS_MODE=local` in `.env` and start again. Test it with `.venv/bin/python -m app.dataset`.

## Step 6: Run the tests

```bash
.venv/bin/python -m pytest -q
```

## Reading the panel from another computer

If this Ubuntu machine has no screen, do not open port 8000. Use a tunnel from your own computer, then open <http://127.0.0.1:8000> there:

```bash
ssh -N -L 8000:127.0.0.1:8000 USER@ADDRESS
```
