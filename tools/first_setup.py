"""Prepares the project on a new computer. Safe to run again: it never replaces settings.

    Windows:  py -3.12 tools\\first_setup.py            Ubuntu, Mac:  python3.12 tools/first_setup.py
    Add --reader for the free receipt reader (Windows and Linux; Tesseract with Arabic is installed separately, see docs/).

Uses only what Python itself has, because nothing else is installed yet.
"""

from __future__ import annotations

import re
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def make_env(root: Path) -> bool:
    """.env with fresh secrets. False when there is one already."""
    env = root / ".env"
    if env.exists():
        return False
    text = (root / ".env.example").read_text(encoding="utf-8")
    for name, size in (("ADMIN_PASSWORD", 12), ("SESSION_SECRET", 32), ("AUTOMATION_API_KEY", 32), ("N8N_WEBHOOK_KEY", 32)):
        text = re.sub(rf"^{name}=.*$", f"{name}={secrets.token_urlsafe(size)}", text, count=1, flags=re.M)
    env.touch(mode=0o600)
    env.write_text(text, encoding="utf-8")
    return True


def main() -> None:
    if sys.version_info[:2] != (3, 12):
        sys.exit(f"This project uses Python 3.12, and this is {sys.version.split()[0]}. Install 3.12 and run this with it.")
    windows = sys.platform == "win32"
    python = ROOT / ".venv" / ("Scripts/python.exe" if windows else "bin/python")
    if not python.exists():
        print("Making .venv ...", flush=True)
        subprocess.run([sys.executable, "-m", "venv", str(ROOT / ".venv")], check=True)
    pip = [str(python), "-m", "pip", "install", "--disable-pip-version-check", "-q"]
    print("Installing packages ...", flush=True)
    subprocess.run([*pip, "-r", str(ROOT / "requirements.txt")], check=True)
    if "--reader" in sys.argv:
        subprocess.run([*pip, "--no-deps", "-r", str(ROOT / "requirements-server.txt")], check=True)
    made = make_env(ROOT)
    subprocess.run([str(python), "-m", "app.manage", "seed"], check=True, cwd=ROOT)
    run = r".venv\Scripts\python" if windows else ".venv/bin/python"
    print("\nReady." + (" New settings are in .env; the panel's password is ADMIN_PASSWORD there." if made else " Your .env was left as it is.")
          + f"\n  Bot token:  {run} -m app.manage set-token\n  Start:      {run} -m app\n  Shop:       http://127.0.0.1:8000"
            "\n  Panel:      http://127.0.0.1:8000/admin")


if __name__ == "__main__":
    main()
