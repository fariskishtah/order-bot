"""Connecting a shop's WhatsApp, step by step.

    python -m app.whatsapp_setup --client NAME save        # type Meta's values (hidden); saved on this computer only
    python -m app.whatsapp_setup --client NAME test        # connect it, customers still get Telegram (or: on, off)
    python -m app.whatsapp_setup --client NAME connect     # register the number and give Meta our address (asks first)
    python -m app.whatsapp_setup --client NAME check       # which step is missing; reads only
    python -m app.whatsapp_setup --client NAME templates   # submit the texts in whatsapp_chat.py for approval (asks first)

Saving does not switch WhatsApp on. `test` connects it while customers still get Telegram (add ?whatsapp to an order page's
address to try it), `on` shows it to everybody. After either, the shop has to start again: `python -m tools.server settings`
when it runs on a server. For connect and check, add --host shop.example.com when the shop is not on this computer.
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import secrets
import tempfile
from pathlib import Path

import httpx
from dotenv import dotenv_values

from .config import Settings, client_paths, load_settings
from .shop import DEFAULT_CLIENT
from .whatsapp_chat import GRAPH, LANGUAGE, TEMPLATES

PROBE = "check-12345"
ASK = {  # name in .env: (what to type, what it must look like, hidden)
    "WA_APP_ID": ("App ID", r"\d+", False),
    "WA_APP_SECRET": ("App secret", r"[0-9a-f]{32}", True),
    "WA_TOKEN": ("توكن الـ System user", r"[A-Za-z0-9_-]{50,}", True),
    "WA_WABA_ID": ("WhatsApp account ID", r"\d+", False),
    "WA_PHONE_NUMBER_ID": ("Phone number ID (مش رقم التليفون)", r"\d+", False),
    "WA_NUMBER": ("رقم الواتساب بكود الدولة، زي ‎+201000000000", r"\+?[1-9][\d ]{9,18}", False),
}
EXAMPLES = {"order_confirmed": ["SM-1234", "2,350 ج.م"], "deposit_reminder": ["SM-1234", "100 ج.م"],
            "deposit_part": ["40 ج.م", "SM-1234", "60 ج.م"], "new_picture_needed": ["SM-1234"], "order_cancelled": ["SM-1234"]}


class Refused(Exception):
    pass


def _write(env_file: Path, new: dict[str, str]) -> None:
    kept = [line for line in env_file.read_text(encoding="utf-8").splitlines()
            if line.split("=")[0].strip() not in new] if env_file.exists() else []
    handle, temporary = tempfile.mkstemp(dir=env_file.parent, prefix=".env-")  # readable by this user only
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write("\n".join([*kept, *(f"{name}='{value}'" for name, value in new.items())]) + "\n")
        os.replace(temporary, env_file)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def switch(env_file: Path, to: str) -> None:
    saved = dotenv_values(env_file) if env_file.exists() else {}
    if to != "off" and (missing := [name for name in [*ASK, "WA_VERIFY_TOKEN"] if not saved.get(name)]):
        raise Refused(f"ناقص: {', '.join(missing)}. ابدأ بـ save.")
    _write(env_file, {"WHATSAPP": to})


def save(env_file: Path, values: dict[str, str]) -> None:
    for name, (label, form, _) in ASK.items():
        if not re.fullmatch(form, values.get(name, "")):
            raise Refused(f"القيمة دي شكلها مش مظبوط: {label}")
    old = dotenv_values(env_file) if env_file.exists() else {}
    _write(env_file, values | {"WA_VERIFY_TOKEN": old.get("WA_VERIFY_TOKEN") or secrets.token_urlsafe(32)})


def _missing(settings: Settings) -> list[str]:
    names = ("wa_token", "wa_app_id", "wa_app_secret", "wa_waba_id", "wa_phone_number_id", "wa_verify_token", "wa_number", "public_url")
    return [n.upper() for n in names if not getattr(settings, n)]


def _get(client: httpx.Client, path: str, token: str, **params) -> dict:
    answer = client.get(f"{GRAPH}/{path}", params=params, headers={"Authorization": f"Bearer {token}"}).json()
    if error := answer.get("error"):
        raise Refused(f"Meta قالت {error.get('code')}: {error.get('message', '')}"[:200])
    return answer


def _post(client: httpx.Client, path: str, token: str, **body) -> None:
    answer = client.post(f"{GRAPH}/{path}", headers={"Authorization": f"Bearer {token}"}, **body).json()
    if error := answer.get("error"):
        raise Refused(f"{path.split('/')[-1]}: Meta قالت {error.get('code')}: {error.get('message', '')}"[:200])


def _answers(s: Settings, client: httpx.Client) -> bool:
    reply = client.get(f"{s.public_url}/whatsapp/webhook",
                       params={"hub.mode": "subscribe", "hub.verify_token": s.wa_verify_token, "hub.challenge": PROBE})
    return reply.status_code == 200 and reply.text == PROBE


def connect(s: Settings, client: httpx.Client, ask_pin=lambda: getpass.getpass("PIN من 6 أرقام للرقم (اكتبه عندك في ورقة): ").strip()) -> None:
    """The steps Meta has no button for. Meta calls our address during the last one, so the shop must be answering already."""
    if missing := _missing(s):
        raise Refused(f"ناقص: {', '.join(missing)}")
    if not _answers(s, client):
        raise Refused("المحل مش بيرد على عنوان الواتساب. لازم WHATSAPP=test أو on، والمحل شغال على السيرفر.")
    if _get(client, s.wa_phone_number_id, s.wa_token, fields="status").get("status") != "CONNECTED":
        pin = ask_pin()
        if not re.fullmatch(r"[0-9]{6}", pin):
            raise Refused("الـ PIN لازم يكون 6 أرقام.")
        _post(client, f"{s.wa_phone_number_id}/register", s.wa_token, json={"messaging_product": "whatsapp", "pin": pin})
    _post(client, f"{s.wa_waba_id}/subscribed_apps", s.wa_token)
    _post(client, f"{s.wa_app_id}/subscriptions", f"{s.wa_app_id}|{s.wa_app_secret}", data={
        "object": "whatsapp_business_account", "callback_url": f"{s.public_url}/whatsapp/webhook", "verify_token": s.wa_verify_token, "fields": "messages"})


def check(s: Settings, client: httpx.Client) -> list[tuple[str, bool, str]]:
    if missing := _missing(s):
        return [("البيانات", False, ", ".join(missing))]
    address = f"{s.public_url}/whatsapp/webhook"
    found = []

    def look(name, judge):
        try:
            ok, note = judge()
        except Refused as exc:
            ok, note = False, str(exc)
        except Exception as exc:  # noqa: BLE001 - one broken check must not hide the others, nor show an address with a secret in it
            ok, note = False, type(exc).__name__
        found.append((name, ok, note))

    def number():
        a = _get(client, s.wa_phone_number_id, s.wa_token, fields="status,platform_type,name_status")
        return a.get("status") == "CONNECTED" and a.get("platform_type") == "CLOUD_API", f"{a.get('status')}, {a.get('platform_type')}, الاسم {a.get('name_status')}"

    def health():
        h = _get(client, s.wa_phone_number_id, s.wa_token, fields="health_status").get("health_status") or {}
        stuck = [f"{e.get('entity_type')}: " + "; ".join(x.get("error_description", "") for x in e.get("errors", []))
                 for e in h.get("entities", []) if e.get("can_send_message") != "AVAILABLE"]
        return h.get("can_send_message") == "AVAILABLE", " | ".join(stuck) or str(h.get("can_send_message"))

    def webhook():
        registered = _get(client, f"{s.wa_app_id}/subscriptions", f"{s.wa_app_id}|{s.wa_app_secret}").get("data", [])
        return any(r.get("object") == "whatsapp_business_account" and r.get("active") and r.get("callback_url") == address
                   and "messages" in [f.get("name") for f in r.get("fields", [])] for r in registered), f"محتاج العنوان {address} وخانة messages"

    def answers():
        return _answers(s, client), "لازم WHATSAPP=test أو on والبرنامج شغال على العنوان ده"

    def templates():
        status = _templates(s, client)
        waiting = [f"{n} ({status.get(n, 'ما اتبعتش')})" for n in TEMPLATES if status.get(n) != "APPROVED"]
        return not waiting, ", ".join(waiting)

    look("الرقم شغال", number)
    look("مسموح بالإرسال", health)
    look("الرقم تبع الحساب", lambda: (s.wa_phone_number_id in [n.get("id") for n in _get(client, f"{s.wa_waba_id}/phone_numbers", s.wa_token).get("data", [])],
                                     "WA_WABA_ID و WA_PHONE_NUMBER_ID مش لبعض"))
    look("التطبيق مشترك في الحساب", lambda: (s.wa_app_id in [(a.get("whatsapp_business_api_data") or {}).get("id") for a in _get(
        client, f"{s.wa_waba_id}/subscribed_apps", s.wa_token).get("data", [])], "محتاج POST /WABA_ID/subscribed_apps"))
    look("عنوان الاستقبال متسجل", webhook)
    look("البرنامج بيرد على Meta", answers)
    look("القوالب موافق عليها", templates)
    return found


def _templates(s: Settings, client: httpx.Client) -> dict[str, str]:
    listed = _get(client, f"{s.wa_waba_id}/message_templates", s.wa_token, fields="name,language,status", limit=200).get("data", [])
    return {t["name"]: t.get("status", "") for t in listed if t.get("language") == LANGUAGE}


def submit_templates(s: Settings, client: httpx.Client) -> list[str]:
    there, done = _templates(s, client), []
    for name, text in TEMPLATES.items():
        if name in there:
            continue
        answer = client.post(f"{GRAPH}/{s.wa_waba_id}/message_templates", headers={"Authorization": f"Bearer {s.wa_token}"}, json={
            "name": name, "language": LANGUAGE, "category": "utility", "parameter_format": "positional",
            "components": [{"type": "body", "text": text, "example": {"body_text": [EXAMPLES[name]]}}]}).json()
        if error := answer.get("error"):
            raise Refused(f"{name}: Meta قالت {error.get('code')}: {error.get('message', '')}"[:200])
        done.append(f"{name}: {answer.get('status')}")
    return done


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.whatsapp_setup")
    parser.add_argument("--client", default=os.getenv("CLIENT", "").strip() or DEFAULT_CLIENT)
    parser.add_argument("command", choices=("save", "test", "on", "off", "connect", "check", "templates"))
    parser.add_argument("--host", help="the shop's address on the internet, when it does not run on this computer")
    args = parser.parse_args()
    try:
        if args.command == "save":
            print("الصق كل قيمة ودوس Enter. طبيعي إن السر والتوكن ما يظهروش وانت بتلصق.\n")
            save(client_paths(args.client)[0], {name: (getpass.getpass if hidden else input)(f"{label}: ").strip()
                                                for name, (label, _, hidden) in ASK.items()})
            print("\n✅ اتحفظوا على الجهاز ده بس. الواتساب لسه مقفول.")
            return
        if args.command in ("test", "on", "off"):
            switch(client_paths(args.client)[0], args.command)
            print("✅ اتكتب. المحل لازم يبدأ من جديد علشان ياخد التغيير.")
            return
        if args.host:
            os.environ["PUBLIC_URL"] = f"https://{args.host}"
        settings = load_settings(args.client)
        with httpx.Client(timeout=20) as client:
            if args.command == "check":
                results = check(settings, client)
                for name, ok, note in results:
                    print(f"{'✅' if ok else '❌'} {name}{'' if ok else f' - {note}'}")
                print("\nراجع بنفسك في صفحات Meta: التطبيق Published، وفي كارت دفع.")
                raise SystemExit(not all(ok for _, ok, _ in results))
            if args.command == "connect":
                if input(f"هسجّل الرقم وأدّي Meta العنوان {settings.public_url}/whatsapp/webhook. اكتب نعم: ").strip() != "نعم":
                    raise Refused("اتلغى.")
                connect(settings, client)
                print("✅ اتوصل. شغّل check.")
                return
            if missing := _missing(settings):
                raise Refused(f"ناقص: {', '.join(missing)}")
            print("\n\n".join(f"{name}:\n{text}" for name, text in TEMPLATES.items()))
            if input("\nأبعتهم لـ Meta للموافقة؟ اكتب نعم: ").strip() != "نعم":
                raise Refused("اتلغى.")
            print("\n".join(submit_templates(settings, client)) or "كلهم هناك بالفعل.")
    except Refused as exc:
        raise SystemExit(f"\n❌ {exc}") from None
    except (KeyboardInterrupt, EOFError):
        raise SystemExit("\nاتلغى.") from None


if __name__ == "__main__":
    main()
