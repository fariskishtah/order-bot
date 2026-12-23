"""Sends one made-up order and one made-up bank message through n8n, to see that n8n and the app reach each other.

    python tools/try_n8n.py [--client SHOP] [--n8n http://localhost:5678]

The app and n8n must be running, with the workflows installed. It adds one made-up order to that shop.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def post(url: str, body: dict, key: str) -> tuple[int, str]:
    request = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", "X-Webhook-Key": key})
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return answer.status, answer.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except OSError as exc:
        return 0, f"no answer ({exc})"


def main() -> None:
    parser = argparse.ArgumentParser(prog="python tools/try_n8n.py")
    parser.add_argument("--client", default="scent-maison")
    parser.add_argument("--n8n", default="http://127.0.0.1:5678")
    asked = parser.parse_args()
    home = ROOT / "clients" / asked.client
    env = ((ROOT if asked.client == "scent-maison" else home) / ".env").read_text(encoding="utf-8")
    sku = tomllib.loads((home / "shop.toml").read_text(encoding="utf-8"))["products"][0]["sku"]
    key = next((line.split("=", 1)[1].strip() for line in env.splitlines() if line.startswith("N8N_WEBHOOK_KEY=")), "")
    order = {"external_id": f"try-{int(time.time())}", "name": "Made-up customer", "phone": "01012345678", "address": "Made-up address, Cairo",
             "items": [{"sku": sku, "quantity": 1}]}
    good = True
    for name, path, body, secret, wanted in (
            ("1 - New order", "new-order", order, key, 200),
            ("A wrong key is refused", "new-order", order, "wrong", 403),
            ("4 - Money received", "bank-sms", {"text": "hello, this is not a bank message"}, key, 200)):
        for _ in range(30):  # n8n needs up to a minute to open the doors of workflows that were just installed
            status, text = post(f"{asked.n8n.rstrip('/')}/webhook/{asked.client}/{path}", body, secret)
            if status != 404:
                break
            time.sleep(2)
        good &= status == wanted
        print(f"{'ok  ' if status == wanted else 'FAIL'} {name}: HTTP {status}{'' if status == wanted else ' ' + text[:300]}")
    sys.exit(0 if good else 1)


if __name__ == "__main__":
    main()
