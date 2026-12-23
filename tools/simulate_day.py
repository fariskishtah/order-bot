"""Thousands of made-up shop days through the real code, to find money that goes to the wrong order.

    python tools/simulate_day.py [days] [first seed] [--unique | --piastres] [--codes] [--no-names]

--unique, --piastres: open orders ask for 101, 102... or 100.11, 100.12...
--codes: the bank writes a code of its own instead of InstaPay's number (CIB, Mashreq). --no-names: it does not say who paid.
Everything is invented and nothing is sent. Every transfer carries a hidden true owner, so each confirmation can be checked.
"""

from __future__ import annotations

import asyncio
import io
import logging
import random
import sys
import tempfile
import zlib
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).parent.parent))
from app import automation, db as db_module, orders, proofs, settlement  # noqa: E402
from app.analysis.base import AnalysisResult, Extraction  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.notifier import Notifier  # noqa: E402
from app.states import OrderStatus as S  # noqa: E402

FIRST = ["منى", "كريم", "سارة", "أحمد", "محمد", "ندى", "عمر", "هبة", "يوسف", "ليلى"]
LAST = ["سعيد", "عادل", "نبيل", "فؤاد", "حسن", "محمود", "إبراهيم", "علي", "شريف", "طارق"]
START = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)


class Clock:
    now = START


for module in (db_module, orders, proofs, settlement, automation):
    module.utcnow = lambda: Clock.now


class Silent:
    def __init__(self):
        self.sent = []

    async def send(self, chat_id, text, reply_markup=None):
        self.sent.append((chat_id, text))
        return len(self.sent)


class Reader:
    mode = "local"

    def __init__(self, extraction):
        self.extraction = extraction

    def analyze(self, image_bytes, media_type, ctx):
        return AnalysisResult(mode="local", status="ok", extraction=self.extraction)


UNIQUE = "piastres" if "--piastres" in sys.argv else "--unique" in sys.argv
CODES, NO_NAMES = "--codes" in sys.argv, "--no-names" in sys.argv


def extra_of(db, order_of, d) -> int:
    """In piastres: the last transfer brings the total to what this order asked for."""
    return orders.get_order(db, order_of[d["user"]])["deposit_piastres"] - 100_00 if UNIQUE and d.get("last") and d["user"] else 0


def bank_number(ref: str) -> str:
    return f"{zlib.crc32(ref.encode()):08X}" if CODES else ref


def picture(n: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (16, 16), (n % 256, n // 256, 7)).save(out, "PNG")
    return out.getvalue()


def a_day(rng: random.Random):
    """Events in time order: (time, kind, details)."""
    events, kinds = [], {}
    for user in range(1, rng.randint(2, 9)):
        t = START + timedelta(minutes=rng.uniform(0, 240))
        name = f"{rng.choice(FIRST)} {' '.join(rng.sample(LAST, rng.choice([1, 1, 2])))}"
        kind = rng.choices(["full", "split", "two_people", "no_photo", "liar", "late", "short"], [50, 15, 5, 8, 10, 6, 6])[0]
        kinds[user] = kind
        events.append((t, "order", dict(user=user, name=name)))
        payer = f"{name} {rng.choice([w for w in LAST if w not in name])}" if rng.random() < .6 else " ".join([rng.choice(FIRST), *rng.sample(LAST, 2)])
        style = rng.choices(["full", "hidden"], [30, 70])[0]
        parts = {"split": rng.choice([[40, 60], [50, 50], [99, 1], [40, 30, 30]]), "two_people": [50, 50], "short": [60]}.get(kind, [100])
        at = t + timedelta(minutes=rng.uniform(2, 60) if kind != "late" else rng.uniform(26 * 60, 40 * 60))
        for n, amount in enumerate(parts):
            last = n == len(parts) - 1 and kind != "short" and rng.random() < .95  # 5 in 100 send the round amount anyway
            ref = str(rng.randrange(10**11, 10**12))
            sender = " ".join([rng.choice(FIRST), *rng.sample(LAST, 2)]) if kind == "two_people" and n else payer
            shown = rng.choices([sender, "", sender.split()[0] + " " + sender.split()[1][0] + "****"], [75, 15, 10])[0]
            if kind != "liar" and rng.random() > .03:  # 3 in 100 bank messages never come
                events.append((at + timedelta(minutes=rng.choice([0, 0, 0, 1, 3, 15])), "sms",
                               dict(user=user, ref=ref, amount=amount, name=shown, at=at, last=last)))
            if kind != "no_photo" and (n == 0 or rng.random() < .6):
                full = style == "full"
                events.append((at + timedelta(minutes=rng.uniform(.3, 6)), "photo", dict(
                    user=user, amount=amount, last=last, ref=ref if full else None, date=at if full or rng.random() < .3 else None)))
            at += timedelta(minutes=rng.uniform(.5, 4) if rng.random() < .8 else rng.uniform(6, 90))
    for _ in range(rng.choice([0, 0, 1, 2])):  # money that has nothing to do with the bot
        at = START + timedelta(minutes=rng.uniform(0, 300))
        events.append((at, "sms", dict(user=None, ref=str(rng.randrange(10**11, 10**12)), amount=rng.choice([100, 100, 50, 700, 3000]),
                                       name=" ".join([rng.choice(FIRST), *rng.sample(LAST, 2)]), at=at)))
    return sorted(events, key=lambda e: e[0]), kinds


async def run_day(seed: int, folder: Path) -> tuple[Counter, list[str]]:
    rng = random.Random(seed)
    events, kinds = a_day(rng)
    settings = Settings(data_dir=folder / str(seed), auto_confirm=True, match_without_reference=True, unique_deposit=UNIQUE, staff_chat_id=999,
                        admin_password="x", session_secret="x", telegram_enabled=False, reminder_minutes=45, expiry_hours=24)
    settings.ensure_dirs()
    db, sender = Database(settings.db_path), Silent()
    db.init_schema()
    notifier = Notifier(db, sender)
    Clock.now = START - timedelta(minutes=1)
    automation.automation_since(db)
    owner, order_of, count = {}, {}, Counter()
    ticks = [(START + timedelta(minutes=m), "tick", {}) for m in [*range(0, 420, 10), *range(420, 50 * 60, 120)]]
    sku = settings.shop.products[0].sku
    for n, (at, kind, d) in enumerate(sorted(events + ticks, key=lambda e: e[0])):
        Clock.now = at
        if kind == "order":
            order = orders.create_order(db, settings, d["name"], "01012345678", "عنوان تجريبي للاختبار، القاهرة", {sku: 1})
            with db.transaction() as conn:
                if not UNIQUE:
                    conn.execute("UPDATE orders SET deposit_piastres = 10000 WHERE id = ?", (order["id"],))
            orders.bind_order(db, order["start_token"], d["user"], d["user"], "t")
            order_of[d["user"]] = order["id"]
        elif kind == "sms":
            settlement.record_transfer(db, reference=bank_number(d["ref"]), amount_piastres=d["amount"] * 100 + extra_of(db, order_of, d),
                                       received_at=d["at"].isoformat(), sender_name="" if NO_NAMES else d["name"])
            owner[bank_number(d["ref"])] = d["user"]
            await settlement.settle(db, settings, notifier)
        elif kind == "photo":
            ex = Extraction(amount_egp=d["amount"] + extra_of(db, order_of, d) / 100, transfer_datetime=d["date"].isoformat() if d["date"] else None,
                            recipient=settings.expected_recipients[0],
                            transaction_reference=d["ref"], transfer_status="success", readable=True)
            outcome = await proofs.handle_proof_upload(db, settings, Reader(ex), notifier, order_id=order_of[d["user"]], telegram_user_id=d["user"],
                                             chat_id=d["user"], image_bytes=picture(n))
            count[outcome.kind] += 0  # shown even when everything went well
            if outcome.kind not in ("processed", "order_confirmed", "under_review", "order_cancelled", "processing"):
                raise RuntimeError(outcome.kind)
        else:
            await settlement.settle(db, settings, notifier)
            await automation.run_staff_alerts(db, settings, notifier)
            await automation.run_expiry(db, settings, notifier)
            await automation.run_reminders(db, settings, notifier)
    wrong = []
    user_of = {v: k for k, v in order_of.items()}
    paid = Counter()
    for t in db.all("SELECT * FROM received_transfers"):
        paid[owner[t["reference_norm"]]] += t["amount_piastres"]
    for t in db.all("SELECT * FROM received_transfers WHERE order_id IS NOT NULL"):
        count["money placed"] += 1
        if owner[t["reference_norm"]] != user_of[t["order_id"]] and paid[user_of[t["order_id"]]] >= 10000:
            count["money placed: swapped between people who really paid"] += 1
        elif owner[t["reference_norm"]] != user_of[t["order_id"]]:
            how = db.one("SELECT details FROM audit_events WHERE order_id = ? AND details LIKE ?", (t["order_id"], f'%"transfer_id": {t["id"]},%'))
            wrong.append(f"seed {seed}: {t['sender_name']!r} money of {owner[t['reference_norm']]} went to {user_of[t['order_id']]} "
                         f"({kinds[user_of[t['order_id']]]}) {how['details'] if how else ''}")
    for user, order_id in order_of.items():
        state, told = orders.get_order(db, order_id)["status"], any(c == 999 and orders.get_order(db, order_id)["order_number"] in t for c, t in sender.sent)
        good = paid[user] >= 10000
        result = "confirmed" if state == S.CONFIRMED else "staff told" if told else "nobody told"
        count[f"{'paid' if good else 'not paid'}: {result}"] += 1
        if good:
            count[f"   {kinds[user]}: {result}"] += 1
        if good and result == "nobody told":
            wrong.append(f"seed {seed}: LOST customer {user} ({kinds[user]}) state {state}")
        if state == S.CONFIRMED and db.one("SELECT COALESCE(SUM(amount_piastres),0) AS n FROM received_transfers WHERE order_id=?", (order_id,))["n"] < 10000:
            wrong.append(f"seed {seed}: confirmed without enough money")
    count["messages to staff"] += sum(c == 999 for c, _ in sender.sent)
    count["days"] += 1
    return count, wrong


def work(seeds: range):
    logging.disable(logging.CRITICAL)
    total, wrong = Counter(), []
    with tempfile.TemporaryDirectory() as folder:
        for seed in seeds:
            c, w = asyncio.run(run_day(seed, Path(folder)))
            total += c
            wrong += w
    return total, wrong


if __name__ == "__main__":
    numbers = [int(a) for a in sys.argv[1:] if a.isdigit()]
    days, first = (numbers + [200, 0][len(numbers):])[:2]
    with ProcessPoolExecutor(6) as pool:
        results = list(pool.map(work, [range(first + n, first + days, 6) for n in range(6)]))
    total = sum((r[0] for r in results), Counter())
    wrong = [w for r in results for w in r[1]]
    for key, value in sorted(total.items()):
        print(f"{value:7}  {key}")
    print(f"{len(wrong):7}  problems")
    print("\n".join(wrong[:12]))
