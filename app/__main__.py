"""Single startup command: `python -m app [--client NAME]` runs the web app and Telegram polling together.

Ctrl+C triggers a clean shutdown: uvicorn stops accepting requests, then the
FastAPI lifespan stops Telegram polling and closes the bot session.

`--service` is for running unattended, where something else starts the program again when it stops (macOS: app/mac_service.py,
a server: Docker). It waits for the internet, writes a log file on a Mac, and stops itself when the bot could not start.
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time

import uvicorn

from .config import load_settings, need_reader
from .main import configure_logging, create_app


def telegram_reachable() -> bool:
    try:
        socket.create_connection(("api.telegram.org", 443), timeout=5).close()
        return True
    except OSError:
        return False


def wait_for_telegram(reachable=telegram_reachable, wait=time.sleep) -> None:
    while not reachable():
        wait(5)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app")
    parser.add_argument("--client", help="which shop in clients/ (default: scent-maison)")
    parser.add_argument("--service", action="store_true", help="unattended: something else starts it again when it stops")
    asked = parser.parse_args()
    settings = load_settings(asked.client)
    need_reader(settings)
    settings.service = asked.service
    on_mac = asked.service and sys.platform == "darwin"
    if on_mac:
        (settings.data_dir / "logs").mkdir(parents=True, exist_ok=True)
    configure_logging(settings, settings.data_dir / "logs" / "shop.log" if on_mac else None)
    if on_mac:  # no sleep while plugged in; ends together with this program
        subprocess.Popen(["/usr/bin/caffeinate", "-is", "-w", str(os.getpid())])
    if asked.service and settings.telegram_enabled and settings.telegram_bot_token:
        wait_for_telegram()
    app = create_app(settings)
    print(f"\n  Storefront: http://{settings.host}:{settings.port}/")
    print(f"  Admin:      http://{settings.host}:{settings.port}/admin\n")
    uvicorn.run(app, host=settings.host, port=settings.port, log_config=None)


if __name__ == "__main__":
    main()
