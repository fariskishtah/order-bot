"""Keeps a shop running on a Mac without Claude or a terminal: macOS starts it at login and again whenever it stops.

    python -m app.mac_service on     --client SHOP
    python -m app.mac_service off    --client SHOP
    python -m app.mac_service status --client SHOP

One file is added, ~/Library/LaunchAgents/com.orderbot.SHOP.plist, and `off` removes it. It holds no secrets.
The Mac does not go to sleep by itself while it is plugged in and the shop runs. Closing the lid still puts it to sleep.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import subprocess
import time
import urllib.request
from pathlib import Path

from .config import PROJECT_ROOT, client_paths, load_settings

AGENTS = Path.home() / "Library" / "LaunchAgents"


def shop_name(text: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", text):
        raise SystemExit("اسم المحل حروف إنجليزي صغيرة وأرقام و - بس.")
    return text


def label(client: str) -> str:
    return f"com.orderbot.{client}"


def job(client: str, root: Path = PROJECT_ROOT) -> bytes:
    return plistlib.dumps({
        "Label": label(client),
        "ProgramArguments": [str(root / ".venv" / "bin" / "python"), "-m", "app", "--client", client, "--service"],
        "WorkingDirectory": str(root),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 20,  # seconds between two starts
        "ProcessType": "Interactive",  # answers customers, so macOS must not slow it down
        "StandardErrorPath": str(client_paths(client)[1] / "logs" / "start-errors.log"),
    })


def launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def answers(client: str) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{load_settings(client).port}/healthz", timeout=3) as reply:
            return reply.status == 200
    except OSError:
        return False


def switch_on(client: str, agents: Path = AGENTS) -> None:
    if answers(client):
        raise SystemExit("المحل شغال فعلاً من مكان تاني. اقفله هناك الأول، لأن البوت ما ينفعش يشتغل مرتين.")
    (client_paths(client)[1] / "logs").mkdir(parents=True, exist_ok=True)
    agents.mkdir(parents=True, exist_ok=True)
    file = agents / f"{label(client)}.plist"
    file.write_bytes(job(client))
    launchctl("bootout", f"gui/{os.getuid()}/{label(client)}")  # an older copy of the job
    done = launchctl("bootstrap", f"gui/{os.getuid()}", str(file))
    if done.returncode:
        file.unlink()
        raise SystemExit(f"الماك رفض يشغّله: {done.stderr.strip()}")
    for _ in range(30):
        if answers(client):
            print("✅ المحل شغال من الماك نفسه، وهيرجع لوحده لو وقف.")
            return
        time.sleep(1)
    print("اتظبط، بس المحل لسه ما ردّش. ممكن يكون مستني النت. جرّب: python -m app.mac_service status")


def switch_off(client: str, agents: Path = AGENTS) -> None:
    launchctl("bootout", f"gui/{os.getuid()}/{label(client)}")
    (agents / f"{label(client)}.plist").unlink(missing_ok=True)
    print("المحل اتقفل، ومش هيشتغل لوحده تاني.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.mac_service")
    parser.add_argument("do", choices=("on", "off", "status"))
    parser.add_argument("--client", type=shop_name, required=True)
    asked = parser.parse_args()
    if asked.do == "on":
        switch_on(asked.client)
    elif asked.do == "off":
        switch_off(asked.client)
    else:
        known = launchctl("print", f"gui/{os.getuid()}/{label(asked.client)}").returncode == 0
        print("التشغيل الثابت:", "متظبط" if known else "مش متظبط", "| المحل:", "بيرد" if answers(asked.client) else "مش بيرد")


if __name__ == "__main__":
    main()
