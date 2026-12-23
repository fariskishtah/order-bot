"""Demo management commands.

    python -m app.manage seed            # create fictional demo orders (idempotent)
    python -m app.manage make-fixtures   # (re)generate synthetic screenshots; --fresh for new image hashes
    python -m app.manage reset-demo      # delete demo records and their uploads (asks for confirmation)
    python -m app.manage set-token       # paste the BotFather token (hidden) and save it to .env
    python -m app.manage set-ai-key      # paste the Claude API key (hidden) and save it to .env
    python -m app.manage new-client luna # a new shop: clients/luna/shop.toml and its own .env
    python -m app.manage check-client luna

Add --client <name> before the command to work on one shop.
"""

from __future__ import annotations

import argparse
import getpass
import re
import secrets
import subprocess
import sys
from pathlib import Path

import anthropic
import httpx
from dotenv import set_key

from .config import client_paths, load_settings
from .db import Database
from .demo import make_fixtures, reset_demo, seed
from .shop import CLIENTS_DIR, DEFAULT_CLIENT, ShopFileError, load_shop


def _hidden_input(prompt: str) -> str:
    text = getpass.getpass(prompt)
    if not text.strip() and sys.platform == "darwin":
        text = subprocess.run(["pbpaste"], capture_output=True, text=True).stdout
    return text


def set_ai_key(env_file: Path) -> int:
    found = re.search(r"sk-ant-[A-Za-z0-9_-]{20,}", _hidden_input("Copy the Claude API key, then just press Enter here: "))
    if not found:
        print("No Claude key found in what you copied. Nothing was saved. Copy it and try again.")
        return 1
    try:
        anthropic.Anthropic(api_key=found.group(), timeout=15).models.list(limit=1)  # free
    except anthropic.AuthenticationError:
        print("Claude rejected this key. Nothing was saved.")
        return 1
    except anthropic.APIError as exc:
        print(f"Could not check the key ({type(exc).__name__}). Nothing was saved.")
        return 1
    set_key(env_file, "ANTHROPIC_API_KEY", found.group(), quote_mode="never")
    print("Saved. Restart the app and the bot will answer with Claude.")
    return 0


def new_client(slug: str) -> int:
    home = CLIENTS_DIR / slug
    if home.exists():
        print(f"{home} already exists. Nothing was changed.")
        return 1
    try:
        load_shop(slug)
    except ShopFileError as exc:
        if "not a valid" in str(exc):
            print(exc)
            return 1
    home.mkdir()
    (home / "shop.toml").write_text((CLIENTS_DIR / "luna-boutique" / "shop.toml").read_text(encoding="utf-8"), encoding="utf-8")
    ports = [8000] + [load_settings(p.parent.name).port for p in CLIENTS_DIR.glob("*/.env")]
    env = home / ".env"
    env.touch(mode=0o600)
    env.write_text("\n".join([
        "TELEGRAM_BOT_TOKEN=", f"PORT={max(ports) + 1}", f"ADMIN_PASSWORD={secrets.token_urlsafe(12)}",
        f"SESSION_SECRET={secrets.token_urlsafe(32)}", f"AUTOMATION_API_KEY={secrets.token_urlsafe(32)}",
        f"N8N_WEBHOOK_KEY={secrets.token_urlsafe(32)}", "ANALYSIS_MODE=local", "ANTHROPIC_API_KEY=", "LOCAL_AI_MODEL=", "STAFF_CHAT_ID=0",
        "AUTO_CONFIRM=false"]) + "\n")
    print(f"Created {home}\n1. Edit shop.toml: name, products, prices, InstaPay account.\n"
          f"2. python -m app.manage check-client {slug}\n3. python -m app.manage --client {slug} set-token\n"
          f"4. python -m app --client {slug}\n5. python n8n/build.py --client {slug} --install\n"
          "The staff password is in its .env file. AUTO_CONFIRM starts off: staff confirm until you trust it.")
    return 0


def check_client(slug: str) -> int:
    try:
        shop = load_shop(slug)
    except ShopFileError as exc:
        print(exc)
        return 1
    print(f"OK: {shop.name}, {len(shop.products)} products, deposit {shop.deposit_piastres / 100:g} EGP to {shop.accounts[0]}"
          + (" (DEMO)" if shop.demo else ""))
    if not any("@" not in a for a in shop.accounts):
        print("Note: add the account's mobile number to payment.accounts too. Most InstaPay screens show the number, not the address.")
    return 0


def set_token(env_file: Path) -> int:
    text = _hidden_input("Copy the BotFather token (or its whole message), then just press Enter here: ")
    found = re.search(r"\b\d{6,}:[A-Za-z0-9_-]{30,}", text)
    if not found:
        print("No bot token found in what you copied. Nothing was saved. Copy it and try again.")
        return 1
    token = found.group()
    try:
        reply = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=15).json()
    except (httpx.HTTPError, ValueError):  # do not print the error: it can contain the token
        print("Could not reach Telegram. Nothing was saved.")
        return 1
    if not reply.get("ok"):
        print("Telegram rejected this token. Nothing was saved.")
        return 1
    set_key(env_file, "TELEGRAM_BOT_TOKEN", token, quote_mode="never")
    print(f"Saved. Bot: @{reply['result']['username']}. Restart the app to connect it.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.manage")
    parser.add_argument("--client", default=DEFAULT_CLIENT, help="which shop in clients/")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="create fictional demo orders")
    fx = sub.add_parser("make-fixtures", help="generate synthetic screenshot fixtures")
    fx.add_argument("--fresh", action="store_true", help="add a random marker so image hashes change")
    rs = sub.add_parser("reset-demo", help="delete demo records and their upload files")
    rs.add_argument("--yes", action="store_true", help="skip the interactive confirmation")
    sub.add_parser("set-token", help="paste the Telegram bot token and save it to .env")
    sub.add_parser("set-ai-key", help="paste the Claude API key and save it to .env")
    for name in ("new-client", "check-client"):
        sub.add_parser(name).add_argument("name")
    args = parser.parse_args(argv)
    if args.command == "new-client":
        return new_client(args.name)
    if args.command == "check-client":
        return check_client(args.name)
    settings = load_settings(args.client)
    if args.command in ("set-token", "set-ai-key"):
        return (set_token if args.command == "set-token" else set_ai_key)(client_paths(args.client)[0])

    settings.ensure_dirs()
    db = Database(settings.db_path)
    db.init_schema()

    if args.command == "seed":
        created = seed(db, settings)
        print("Created demo orders: " + ", ".join(created) if created else "Demo seed data already present.")
    elif args.command == "make-fixtures":
        for path in make_fixtures(settings, fresh_variants=args.fresh):
            print(f"wrote {path}")
    elif args.command == "reset-demo":
        if not args.yes:
            print("This deletes every DEMO order, proof, audit event and notification, plus their uploaded images.")
            if input('Type RESET to continue: ').strip() != "RESET":
                print("Cancelled; nothing was deleted.")
                return 1
        result = reset_demo(db, settings)
        print(f"Deleted {result['orders']} demo orders and {result['files']} uploaded files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
