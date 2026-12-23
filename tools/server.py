"""Moves a shop to its server, updates it there, and brings copies of its data back. Runs on your own computer (Mac, Linux or Windows).

    python -m tools.server send SHOP --to ubuntu@ADDRESS --host shop.example.com              new code, same data
    python -m tools.server send SHOP --to ... --host ... --first                              also the settings and all orders
    python -m tools.server settings SHOP --to ... --host ...                                  new settings only (.env), then start again
    python -m tools.server backup SHOP --to ubuntu@ADDRESS                                    a checked copy into clients/SHOP/data/server-backups

Secrets go through ssh only and are never printed. The bot can run in one place at a time: stop it here before --first.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import re
import secrets
import sqlite3
import subprocess
import tarfile
import tempfile
import urllib.request
from datetime import datetime
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
CODE = ("app", "deploy", "fixtures", "dataset", "requirements.txt", "requirements-server.txt", ".dockerignore")
MAC_ONLY = {"HOST", "PORT", "BANK_SMS_FOLDER", "LOCAL_AI_MODEL", "LOCAL_AI_URL", "N8N_URL", "N8N", "SERVER_N8N", "DATA_DIR", "PUBLIC_URL"}
KEEP_COPIES = 30


def shop_name(text: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", text):
        raise SystemExit("Shop names have small letters, digits and dashes only.")
    return text


def _names(line: str) -> str:
    return line.split("=")[0].strip()


def server_env(mac: str) -> str:
    """The app does n8n's work by itself on a server, unless SERVER_N8N=on says that n8n runs there too (deploy/n8n)."""
    asked = (dotenv_values(stream=io.StringIO(mac), interpolate=False).get("SERVER_N8N") or "").lower()
    n8n = "on" if asked in {"1", "true", "yes", "on"} else "off"
    return "\n".join([line for line in mac.splitlines() if _names(line) not in MAC_ONLY] + [f"N8N={n8n}"]) + "\n"


def ensure_phone_key(env_file: Path) -> bool:
    """The key that the shop's phone sends with each bank message. True when a new one was made."""
    text = env_file.read_text(encoding="utf-8")
    if dotenv_values(env_file, interpolate=False).get("BANK_PHONE_KEY"):
        return False
    handle, temporary = tempfile.mkstemp(dir=env_file.parent, prefix=".env-")  # readable by this user only
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        file.write(text.rstrip("\n") + f"\nBANK_PHONE_KEY={secrets.token_hex(24)}\n")
    os.replace(temporary, env_file)
    return True


def _plain(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    if "__pycache__" in info.name or info.name.endswith(".DS_Store"):
        return None
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


def pack_code(root: Path, shop: str) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name in CODE:
            tar.add(root / name, name, filter=_plain)
        for file in sorted((root / "clients" / shop).iterdir()):
            if file.is_file() and file.suffix in (".toml", ".svg", ".png"):
                tar.add(file, f"clients/{shop}/{file.name}", filter=_plain)
    return out.getvalue()


def pack_data(data: Path) -> bytes:
    out = io.BytesIO()
    with tempfile.TemporaryDirectory() as folder, tarfile.open(fileobj=out, mode="w:gz") as tar:
        copy = Path(folder) / "shop.sqlite3"
        with contextlib.closing(sqlite3.connect(data / "shop.sqlite3")) as source, contextlib.closing(sqlite3.connect(copy)) as target:
            source.backup(target)
            target.execute("PRAGMA journal_mode=DELETE")
        if fault := check_copy(copy):
            raise SystemExit(f"The orders file is damaged: {fault}")
        tar.add(copy, "shop.sqlite3", filter=_plain)
        if (data / "uploads").exists():
            tar.add(data / "uploads", "uploads", filter=_plain)
    return out.getvalue()


def check_copy(database: Path) -> str | None:
    try:
        with contextlib.closing(sqlite3.connect(database)) as db:
            answer = db.execute("PRAGMA integrity_check").fetchone()[0]
            return None if answer == "ok" else answer
    except sqlite3.DatabaseError as exc:
        return str(exc)


class Server:
    def __init__(self, to: str, key: str | None, port: int):
        self.base = ["ssh", "-p", str(port), "-o", "StrictHostKeyChecking=accept-new", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
                     *(["-i", key, "-o", "IdentitiesOnly=yes"] if key else []), to]

    def run(self, command: str, send: bytes | None = None, keep: bool = False) -> bytes:
        done = subprocess.run([*self.base, f"set -e; cd /opt/shops; {command}"], input=send, stdout=subprocess.PIPE if keep else None,
                              stdin=subprocess.DEVNULL if send is None else None)
        if done.returncode:
            raise SystemExit("The server refused this step. Nothing after it was done.")
        return done.stdout or b""


def running_here(env_file: Path) -> bool:
    port = dotenv_values(env_file, interpolate=False).get("PORT") or "8000"
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3)
        return True
    except OSError:
        return False


def _write_settings(server: Server, shop: str) -> None:
    text = (ROOT / "clients" / shop / ".env").read_text(encoding="utf-8")
    server.run(f"umask 077; rm -f clients/{shop}/.env; cat > clients/{shop}/.env", server_env(text).encode())


def send_settings(server: Server, shop: str, host: str) -> None:
    _write_settings(server, shop)
    server.run(f"bash deploy/on-server.sh start {shop} {host}")


def send(server: Server, shop: str, host: str, first: bool) -> None:
    home = ROOT / "clients" / shop
    if first:
        if running_here(home / ".env"):
            raise SystemExit("The shop is still running on this computer. Stop it first: one bot cannot run in two places.")
        if not dotenv_values(home / ".env", interpolate=False).get("BANK_SMS_SENDER"):
            raise SystemExit(f"BANK_SMS_SENDER is empty in clients/{shop}/.env. Write the bank's sender name there, exactly as it appears on the phone.")
        ensure_phone_key(home / ".env")
        data = pack_data(home / "data")  # before touching the server, so a damaged file stops here
        server.run(f"if sudo test -e /opt/shop-data/{shop}/shop.sqlite3; then echo 'This shop already has orders on the server; they are not replaced.'; exit 1; fi")
    print("Sending the code...")
    server.run("rm -rf app deploy fixtures dataset && tar -xzf -", pack_code(ROOT, shop))
    if first:
        print("Sending the settings and the orders...")
        _write_settings(server, shop)
        server.run(f"sudo install -d -m 700 /opt/shop-data/{shop} && sudo tar -C /opt/shop-data/{shop} -xzf -", data)
    print("Building and starting (the first time takes a few minutes)...")
    server.run(f"bash deploy/on-server.sh start {shop} {host}")


def backup(server: Server, shop: str) -> Path:
    folder = ROOT / "clients" / shop / "data" / "server-backups"
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    raw = server.run(f"bash deploy/on-server.sh snapshot {shop}", keep=True)
    with tempfile.TemporaryDirectory() as there, tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        tar.extract("shop.sqlite3", there, filter="data")
        if fault := check_copy(Path(there) / "shop.sqlite3"):
            raise SystemExit(f"The copy is damaged and was not kept: {fault}")
    target = folder / f"{shop}-{datetime.now():%Y-%m-%d-%H%M%S}.tar.gz"
    target.touch(mode=0o600)
    target.write_bytes(raw)
    for old in sorted(folder.glob(f"{shop}-????-??-??-??????.tar.gz"))[:-KEEP_COPIES]:
        old.unlink()
    return target


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m tools.server")
    parser.add_argument("do", choices=("send", "settings", "backup"))
    parser.add_argument("shop", type=shop_name)
    parser.add_argument("--to", required=True, help="user@address of the server")
    parser.add_argument("--host", help="the shop's address on the internet, without https://")
    parser.add_argument("--key", help="ssh key file")
    parser.add_argument("--port", type=int, default=22)
    parser.add_argument("--first", action="store_true", help="also send the settings and the orders")
    asked = parser.parse_args()
    server = Server(asked.to, asked.key, asked.port)
    if asked.do == "backup":
        print(f"Kept a checked copy: {backup(server, asked.shop)}")
        return
    if not asked.host or not re.fullmatch(r"[a-z0-9.-]+", asked.host):
        parser.error("send and settings need --host, for example shop.example.com")
    if asked.do == "settings":
        send_settings(server, asked.shop, asked.host)
        return
    send(server, asked.shop, asked.host, asked.first)


if __name__ == "__main__":
    main()
