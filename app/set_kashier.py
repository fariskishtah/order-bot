"""Asks for Kashier's TEST credentials and saves them in .env. Run: python -m app.set_kashier

Nothing typed here is shown, printed or sent anywhere.
"""

from __future__ import annotations

import getpass
import os
import re
import tempfile
from pathlib import Path

from .config import client_paths
from .shop import DEFAULT_CLIENT


class Refused(Exception):
    pass


def save(env_file: Path, mid: str, api_key: str, secret_key: str) -> None:
    if not all((mid, api_key, secret_key)):
        raise Refused("في خانة فاضية.")
    if any(re.search(r"[\s'\"\\]", value) for value in (mid, api_key, secret_key)):
        raise Refused("في مسافة أو علامة غريبة في واحدة من القيم. انسخها تاني.")
    if not re.fullmatch(r"MID-[\w-]+", mid):
        raise Refused("الـ Merchant ID لازم يبدأ بـ MID-")
    if api_key.startswith("ksk_") or api_key == secret_key:
        raise Refused("شكلك حطيت الـ Secret Key مكان الـ Payment API Key.")
    if secret_key.startswith("ksk_live_"):
        raise Refused("ده مفتاح فلوس حقيقية. حوّل اللوحة لوضع التجربة وهات مفتاح بيبدأ بـ ksk_test_")
    new = {"KASHIER_MODE": "test", "KASHIER_MID": mid, "KASHIER_API_KEY": api_key, "KASHIER_SECRET_KEY": secret_key}
    kept = [line for line in env_file.read_text(encoding="utf-8").splitlines()
            if line.split("=")[0].strip() not in new] if env_file.exists() else []
    text = "\n".join([*kept, *(f"{name}='{value}'" for name, value in new.items())]) + "\n"
    handle, temporary = tempfile.mkstemp(dir=env_file.parent, prefix=".env-")  # readable by this user only
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
        os.replace(temporary, env_file)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def main() -> None:
    env_file, _ = client_paths(os.getenv("CLIENT", "").strip() or DEFAULT_CLIENT)
    print("الصق كل قيمة ودوس Enter. طبيعي إن مفيش حاجة هتظهر وانت بتلصق.\n")
    try:
        values = [getpass.getpass(f"{number}) {name}: ").strip()
                  for number, name in enumerate(("Merchant ID (MID-...)", "Payment API Key", "Secret Key"), 1)]
        save(env_file, *values)
    except Refused as exc:
        raise SystemExit(f"\n❌ ما اتحفظش حاجة. {exc}\nشغّل الأمر تاني.") from None
    except (KeyboardInterrupt, EOFError):
        raise SystemExit("\nاتلغى، وما اتحفظش حاجة.") from None
    print("\n✅ اتحفظوا على جهازك بس. ارجع للمحادثة واكتب: حطيت البيانات")


if __name__ == "__main__":
    main()
