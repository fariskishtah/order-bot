"""Sends one made-up order and one made-up bank message through n8n, to see that n8n and the app reach each other.

    python tools/try_n8n.py [http://localhost:5678]        demo shop only; the app and n8n must be running
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5678").rstrip("/") + "/webhook/scent-maison/"


def post(path: str, body: dict, key: str) -> tuple[int, str]:
    request = urllib.request.Request(BASE + path, json.dumps(body).encode(), {"Content-Type": "application/json", "X-Webhook-Key": key})
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return answer.status, answer.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except OSError as exc:
        return 0, f"no answer ({exc})"


def main() -> None:
    env = (Path(__file__).resolve().parent.parent / ".env").read_text(encoding="utf-8")
    key = next((line.split("=", 1)[1].strip() for line in env.splitlines() if line.startswith("N8N_WEBHOOK_KEY=")), "")
    order = {"external_id": f"try-{int(time.time())}", "name": "Made-up customer", "phone": "01012345678", "address": "Made-up address, Cairo",
             "items": [{"sku": "SM-OUD-100", "quantity": 1}]}
    good = True
    for name, path, body, secret, wanted in (
            ("1 - New order", "new-order", order, key, 200),
            ("A wrong key is refused", "new-order", order, "wrong", 403),
            ("4 - Money received", "bank-sms", {"text": "hello, this is not a bank message"}, key, 200)):
        status, text = post(path, body, secret)
        good &= status == wanted
        print(f"{'ok  ' if status == wanted else 'FAIL'} {name}: HTTP {status}{'' if status == wanted else ' ' + text[:300]}")
    sys.exit(0 if good else 1)


if __name__ == "__main__":
    main()
