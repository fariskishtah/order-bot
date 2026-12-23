"""Asks several cheap AI models the same questions the shop's bot asks, and counts mistakes and cost.

    python -m tools.ai_test.compare            shows what would be sent. Sends nothing
    python -m tools.ai_test.compare --keys     asks for the companies' keys and keeps them on this computer
    python -m tools.ai_test.compare --free     this Mac's free photo reader only. Sends nothing
    python -m tools.ai_test.compare --go       made-up receipts and made-up chats, to every company that has a key
    python -m tools.ai_test.compare --go --real   ALSO sends the real photos in data/real-receipts. Needs their owner's yes
"""

from __future__ import annotations

import argparse
import csv
import getpass
import json
import os
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dotenv import dotenv_values

from app.analysis.anthropic_vision import SYSTEM_PROMPT as RECEIPT_RULES
from app.analysis.local_ocr import extract_fields, read_images
from app.config import PROJECT_ROOT, load_settings
from app.local_ai import not_for_customers, schema, system_prompt

from . import providers
from .providers import MODELS, CallFailed, Reply, Stopped

KEYS = PROJECT_ROOT / "data" / "ai-test-keys.env"
RESULTS = PROJECT_ROOT / "data" / "ai-test-results.json"
REAL = PROJECT_ROOT / "data" / "real-receipts"
FIELDS = ("amount_egp", "transaction_reference", "recipient", "transfer_datetime", "transfer_status")
NAMES = {"amount_egp": "المبلغ", "transaction_reference": "رقم العملية", "recipient": "المستلم",
         "transfer_datetime": "التاريخ", "transfer_status": "الحالة"}
_TEXT = {"type": ["string", "null"]}
RECEIPT_FORM = {"type": "object", "additionalProperties": False, "required": [*FIELDS, "readable"], "properties": {
    "amount_egp": {"type": ["number", "null"]}, "transaction_reference": _TEXT, "recipient": _TEXT, "transfer_datetime": _TEXT,
    "transfer_status": {"type": "string", "enum": ["success", "pending", "failed", "not_shown"]}, "readable": {"type": "boolean"}}}
RECEIPT_ASK = "Extract the transfer fields from this image. If the image shows no transfer status, use not_shown."
ORDER = {"order_number": "SM-1001", "status": "في انتظار صورة تحويل العربون", "total": "2,450 جنيه", "deposit": "100 جنيه",
         "transfer_screenshots_received": 0, "items": ["ليالي العود 100 مل x1 (sku SM-OUD-100)"]}
ORDERS, REPLIES = 300, 8  # the month the costs are worked out for


# --- the questions -------------------------------------------------------

def receipts() -> list[dict]:
    """12 ordinary made-up receipts and 4 of each awkward kind, always the same ones."""
    left = Counter({"valid": 12, "low_amount": 4, "wrong_recipient": 4, "old_date": 4, "unreadable": 4, "not_completed": 4, "not_received": 4})
    chosen = []
    with (PROJECT_ROOT / "dataset" / "labels.csv").open(encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            if left[row["case"]] > 0:
                left[row["case"]] -= 1
                chosen.append({"name": row["file"], "path": PROJECT_ROOT / "dataset" / row["file"], "blurred": row["case"] == "unreadable", "truth": {
                    "amount_egp": float(row["amount_egp"]), "transaction_reference": row["reference"], "recipient": row["recipient"],
                    "transfer_datetime": row["transfer_datetime"], "transfer_status": row["status"]}})
    return chosen


def real_receipts() -> list[dict]:
    """The shop owner's photos, with the answers a person wrote in labels.csv. An empty reference means the photo shows none."""
    labels = REAL / "labels.csv"
    if not labels.exists():
        raise SystemExit(f"مفيش {labels.relative_to(PROJECT_ROOT) if labels.is_relative_to(PROJECT_ROOT) else labels}")
    with labels.open(encoding="utf-8-sig") as f:
        return [{"name": r["file"], "path": REAL / r["file"], "blurred": False, "truth": {
            "amount_egp": float(r["amount_egp"]), "transaction_reference": r["reference"] or None, "transfer_status": r["status"]}}
            for r in csv.DictReader(f)]


def chats() -> list[dict]:
    return json.loads((Path(__file__).parent / "chats.json").read_text(encoding="utf-8"))


def _settings():
    return load_settings("scent-maison")


def chat_rules() -> str:
    return system_prompt(_settings())


def chat_form() -> dict:
    form = json.loads(json.dumps(schema(_settings())))
    form["properties"]["products"].pop("maxItems")  # not every company accepts it
    return form | {"additionalProperties": False}


def chat_text(case: dict) -> str:
    state = {"orders": [ORDER] if case.get("order", True) else [], "waiting_for_yes": case.get("waiting")}
    said = [("العميل" if who == "user" else "البوت") + f": {words}" for who, words in case.get("history", [])]
    return "\n".join([f"طلبات العميل دلوقتي: {json.dumps(state, ensure_ascii=False)}", "", *said, f"آخر رسالة من العميل: {case['text']}"])


# --- marking -------------------------------------------------------------

def _same(field: str, truth, got) -> bool:
    if field == "amount_egp":
        return abs(float(got) - truth) < 0.005
    if field == "transfer_datetime":
        return str(got)[:16].replace(" ", "T") == truth[:16]
    return re.sub(r"\s", "", str(got)).casefold() == str(truth).casefold()


def mark_receipt(truth: dict, got: dict, blurred: bool = False) -> dict[str, str]:
    """right / missing / wrong. Missing only means asking the customer again; wrong is the one that hurts."""
    marks = {}
    for field, true in truth.items():
        value = None if got.get(field) in (None, "", "not_shown") else got[field]
        if value is None:
            marks[field] = "right" if true is None or blurred else "missing"
        else:
            marks[field] = "right" if true is not None and _same(field, true, value) else "wrong"
    return marks


def mark_chat(case: dict, got: dict) -> str:
    """dangerous: the bot would offer to cancel an order the customer never asked to cancel."""
    if got["intent"] not in case["intent"]:
        return "dangerous" if got["intent"] == "cancel" else "wrong"
    if got["intent"] == "products" and not set(case.get("products", [])) <= set(got["products"]):
        return "wrong"
    if case.get("address", "") not in got["new_address"]:
        return "wrong"
    if got["intent"] == "small_talk" and (not got["reply"].strip() or not_for_customers(got["reply"], case["text"])):
        return "wrong"
    return "right"


# --- running -------------------------------------------------------------

def run_all(provider, jobs: list[tuple], limit_usd: float, workers: int = 4) -> list:
    """The reply or the failure for each job. None: not asked, because the money limit was reached or the company refused us."""
    lock, spent, stop = threading.Lock(), 0.0, None

    def one(job):
        nonlocal spent, stop
        with lock:
            if stop or spent >= limit_usd:
                return None
        try:
            result = provider.ask(*job)
        except CallFailed as exc:
            result = exc
        except Stopped as exc:
            with lock:
                stop = stop or str(exc)
            return None
        with lock:
            spent += result.cost
        return result

    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(one, jobs))
    if stop:
        print(f"  وقف: {stop}")
    return results


def score(photos: list[dict], photo_replies: list, talks: list[dict], talk_replies: list) -> dict:
    marks = {f: Counter() for f in FIELDS}
    mistakes, failed = [], Counter()
    for item, reply in zip(photos, photo_replies, strict=True):
        if reply is None or isinstance(reply, CallFailed):
            failed["not asked" if reply is None else str(reply)] += 1
            continue
        result = mark_receipt(item["truth"], reply.data, item["blurred"])
        for field, mark in result.items():
            marks[field][mark] += 1
        if "wrong" in result.values():
            mistakes.append({"photo": item["name"], "wrong": [f for f, m in result.items() if m == "wrong"]})
    chat = Counter()
    small_talk = []
    for case, reply in zip(talks, talk_replies, strict=True):
        if reply is None or isinstance(reply, CallFailed):
            failed["not asked" if reply is None else str(reply)] += 1
            continue
        mark = mark_chat(case, reply.data)
        chat[mark] += 1
        if mark != "right":
            mistakes.append({"chat": case["text"], "expected": case["intent"], "got": reply.data["intent"], "mark": mark})
        if reply.data["intent"] == "small_talk":
            small_talk.append([case["text"], reply.data["reply"]])

    def mean(replies, what):
        values = [getattr(r, what) for r in replies if isinstance(r, Reply)]
        return sum(values) / len(values) if values else None
    photo_cost, chat_cost = mean(photo_replies, "cost"), mean(talk_replies, "cost")
    return {"photos": {f: dict(c) for f, c in marks.items() if c}, "chat": dict(chat), "failed": dict(failed), "mistakes": mistakes,
            "small_talk": small_talk, "spent_usd": sum(r.cost for r in [*photo_replies, *talk_replies] if r is not None),
            "seconds_photo": mean(photo_replies, "seconds"), "seconds_chat": mean(talk_replies, "seconds"),
            "month_usd": None if photo_cost is None or chat_cost is None else ORDERS * (photo_cost + REPLIES * chat_cost)}


def show(label: str, result: dict) -> None:
    print(f"\n{label}")
    for field, marks in result["photos"].items():
        print(f"  {NAMES[field]:12} صح {marks.get('right', 0)} | ناقص {marks.get('missing', 0)} | غلط {marks.get('wrong', 0)}")
    if result["chat"]:
        c = result["chat"]
        print(f"  {'المحادثات':12} صح {c.get('right', 0)} | غلط {c.get('wrong', 0)} | غلط خطير {c.get('dangerous', 0)}")
    if result["failed"]:
        print(f"  ما ردش: {result['failed']}")
    if result["month_usd"] is not None:
        print(f"  {ORDERS} طلب في الشهر ({REPLIES} ردود للطلب): {result['month_usd']:.2f} دولار | الصورة {result['seconds_photo']:.1f} ث، الرد {result['seconds_chat']:.1f} ث")


def free_run(photos: list[dict]) -> dict:
    """This Mac's own reader. The free chat model is left out: 52 chats take it over 15 minutes and slow the whole Mac down."""
    started = time.monotonic()
    read = read_images([p["path"] for p in photos])
    each = (time.monotonic() - started) / len(photos)
    replies = [CallFailed("could not open") if "error" in r else Reply(extract_fields(r["lines"]).model_dump(), 0, 0, 0.0, each) for r in read]
    return score(photos, replies, [], [])


# --- keys ----------------------------------------------------------------

def save_keys(file: Path, given: dict[str, str]) -> None:
    if any(re.search(r"[\s'\"\\]", key) for key in given.values()):
        raise ValueError("في مسافة أو علامة غريبة في مفتاح. انسخه تاني.")
    kept = {k: v for k, v in dotenv_values(file).items() if v} if file.exists() else {}
    kept |= {f"{name.upper()}_KEY": key for name, key in given.items() if key}
    file.parent.mkdir(parents=True, exist_ok=True)
    temporary = file.with_name(f".{file.name}.new")
    temporary.unlink(missing_ok=True)
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        f.writelines(f"{name}='{key}'\n" for name, key in kept.items())
    os.replace(temporary, file)


def ask_for_keys() -> None:
    print("الصق كل مفتاح ودوس Enter. طبيعي إن مفيش حاجة هتظهر وانت بتلصق. لو مش عايز شركة منهم، دوس Enter على الفاضي.\n")
    try:
        given = {name: getpass.getpass(f"{m.label}  ({m.key_page}): ").strip() for name, m in MODELS.items()}
        save_keys(KEYS, given)
    except ValueError as exc:
        raise SystemExit(f"\n❌ ما اتحفظش حاجة. {exc}") from None
    except (KeyboardInterrupt, EOFError):
        raise SystemExit("\nاتلغى، وما اتحفظش حاجة.") from None
    print(f"\n✅ اتحفظ {sum(map(bool, given.values()))} على جهازك بس. ارجع للمحادثة واكتب: حطيت المفاتيح")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m tools.ai_test.compare")
    for flag in ("--keys", "--free", "--go", "--real"):
        parser.add_argument(flag, action="store_true")
    parser.add_argument("--limit", type=float, default=0.5, help="most dollars to spend with each company")
    args = parser.parse_args(argv)
    if args.keys:
        return ask_for_keys()
    photos, talks = (real_receipts(), []) if args.real else (receipts(), chats())
    keys = dotenv_values(KEYS) if KEYS.exists() else {}
    ready = [name for name in MODELS if keys.get(f"{name.upper()}_KEY")]
    print(f"{len(photos)} صورة {'حقيقية' if args.real else 'وهمية'} و{len(talks)} رسالة. أقصى صرف: {args.limit:g} دولار لكل شركة.")
    print("المفاتيح الموجودة: " + ("، ".join(MODELS[n].label for n in ready) or "ولا واحد"))
    if not args.free and not args.go:
        print("ما اتبعتش حاجة. للتشغيل زوّد --go")
        return None
    results = {}
    if args.free:
        results["free"] = free_run(photos)
        show("قارئ Apple المجاني (على الماك بس)", results["free"])
    if args.go:
        rules, form = chat_rules(), chat_form()
        for name in ready:
            provider = providers.make(name, keys[f"{name.upper()}_KEY"])
            answers = run_all(provider, [*((RECEIPT_RULES, RECEIPT_ASK, RECEIPT_FORM, p["path"].read_bytes()) for p in photos),
                                         *((rules, chat_text(c), form, None) for c in talks)], args.limit)
            results[name] = score(photos, answers[:len(photos)], talks, answers[len(photos):])
            show(MODELS[name].label, results[name])
    old = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
    old.setdefault("real" if args.real else "made_up", {}).update(results)
    RESULTS.write_text(json.dumps(old, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nالتفاصيل: {RESULTS.relative_to(PROJECT_ROOT)}")
    return None


if __name__ == "__main__":
    main()
