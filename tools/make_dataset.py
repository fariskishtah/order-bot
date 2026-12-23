"""Creates the synthetic payment dataset in dataset/: 285 InstaPay-style receipts and 15 card payments.

All people, references and accounts are invented. Every image carries a DEMO band and a
watermark, and the layouts are generic, not copies of a real app. Needs Playwright and Chrome:
    /opt/homebrew/opt/python@3.14/bin/python3.14 tools/make_dataset.py
"""

import csv
import random
import sys
from datetime import datetime, timedelta
from html import escape
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent / "dataset"
RECIPIENT = "scentmaison.demo@instapay"
CASES = {"valid": 185, "low_amount": 18, "wrong_recipient": 18, "old_date": 14, "unreadable": 14,
         "not_completed": 10, "not_received": 12, "reused_reference": 14}
DECISION = {"valid": "confirm", "low_amount": "ask_again", "wrong_recipient": "ask_again", "old_date": "ask_again",
            "unreadable": "ask_again", "not_completed": "ask_again", "not_received": "wait_for_money",
            "reused_reference": "staff"}
CARDS = 15
FIRST = [("منى", "Mona"), ("أحمد", "Ahmed"), ("سارة", "Sara"), ("كريم", "Karim"), ("نور", "Nour"), ("يوسف", "Youssef"),
         ("هبة", "Heba"), ("عمر", "Omar"), ("ليلى", "Laila"), ("طارق", "Tarek"), ("دينا", "Dina"), ("مازن", "Mazen")]
OTHER = ["perfume.outlet@instapay", "oud.store.eg@instapay", "nour.shop@instapay", "scentmaison.demo2@instapay"]
MONTHS_AR = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
AR_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
THEMES = [("#ffffff", "#1d1d1f", "#77727f", "#6b3fa0"), ("#17161c", "#f4f2f7", "#a59fb0", "#a77be0"),
          ("#f3f6f4", "#17231d", "#6c7a72", "#1f7a55"), ("#fbf7f0", "#2a2620", "#857a68", "#b0752a")]


def make_rows(rng):
    rows, ref_pool = [], []
    cases = [c for c, n in CASES.items() if c != "reused_reference" for _ in range(n)]
    rng.shuffle(cases)
    for _ in range(CASES["reused_reference"]):  # must come after the receipt it copies
        cases.insert(rng.randrange(len(cases) // 3, len(cases) + 1), "reused_reference")
    base = datetime(2026, 12, 1, 10, 0)
    for i, case in enumerate(cases, 1):
        order_at = base + timedelta(minutes=95 * i + rng.randrange(60))
        paid_at = order_at + timedelta(minutes=rng.randrange(2, 90))
        amount = rng.choice([100, 100, 100, 100, 150, 200, 1250, 1850, 2450])
        if case == "low_amount":
            amount = rng.choice([1, 10, 20, 50, 75, 90])
        if case == "old_date":
            paid_at = order_at - timedelta(days=rng.randrange(2, 40), minutes=rng.randrange(600))
        ref = "".join(rng.choice("0123456789") for _ in range(11))
        ref = rng.choice("123456789") + ref
        if case == "reused_reference":
            src = rng.choice(ref_pool)
            ref, amount = src["reference"], src["amount_egp"]
        name_ar, name_en = rng.choice(FIRST)
        row = {"file": f"images/{i:04d}.jpg", "case": case, "expected_decision": DECISION[case], "order_id": f"DS-{i:04d}",
               "order_created_at": order_at.isoformat(), "deposit_egp": 100, "amount_egp": amount,
               "transfer_datetime": paid_at.isoformat(), "reference": ref,
               "recipient": rng.choice(OTHER) if case == "wrong_recipient" else RECIPIENT,
               "sender": f"{name_en.lower()}.demo{rng.randrange(10, 99)}@instapay", "sender_name": name_en,
               "sender_name_ar": name_ar, "status": rng.choice(["pending", "failed"]) if case == "not_completed" else "success",
               "language": rng.choice(["ar", "en"]), "theme": rng.randrange(4)}
        rows.append(row)
        if case == "valid":
            ref_pool.append(row)
    return rows


def receipt_html(r, rng):
    ar = r["language"] == "ar"
    bg, fg, muted, accent = THEMES[r["theme"]]
    when = datetime.fromisoformat(r["transfer_datetime"])
    clock = when.strftime("%I:%M")
    number = f"{r['amount_egp']:,.2f}" if rng.random() < .75 else f"{r['amount_egp']:,}"
    if ar:
        date = f"{when.day} {MONTHS_AR[when.month - 1]} {when.year} {clock} {'ص' if when.hour < 12 else 'م'}"
        amount, fee = f"{number} ج.م", "0.50 ج.م"
        if rng.random() < .3:
            date, amount, fee = (s.translate(AR_DIGITS) for s in (date, amount, fee))
        t = dict(ok="تم التحويل بنجاح", pending="التحويل قيد التنفيذ", failed="فشل التحويل", amount="المبلغ", to="إلى",
                 frm="من", ref="رقم المرجع", date="التاريخ", fee="رسوم الخدمة")
        sender = r["sender_name_ar"]
    else:
        date = when.strftime(rng.choice(["%d %b %Y %I:%M %p", "%d/%m/%Y %H:%M", "%d-%m-%Y %I:%M %p"]))
        amount, fee = rng.choice([f"{number} EGP", f"EGP {number}"]), "0.50 EGP"
        t = dict(ok="Transfer Successful", pending="Transfer Pending", failed="Transfer Failed", amount="Amount", to="To",
                 frm="From", ref="Reference Number", date="Date", fee="Service Fee")
        sender = r["sender_name"]
    title = t["ok"] if r["status"] == "success" else t[r["status"]]
    color = {"success": "#2e9b5b", "pending": "#d08a1d", "failed": "#c9372c"}[r["status"]]
    mark = {"success": "✓", "pending": "…", "failed": "✕"}[r["status"]]
    fields = [(t["frm"], f"{escape(sender)} D****<br><bdi>{r['sender']}</bdi>"),
              (t["to"], ("Scent Maison (DEMO)<br>" if r["recipient"] == RECIPIENT else "") + f"<bdi>{r['recipient']}</bdi>"),
              (t["ref"], f"<bdi>{r['reference']}</bdi>"), (t["date"], date)]
    if rng.random() < .5:
        fields.append((t["fee"], fee))
    if rng.random() < .5:
        fields[0], fields[1] = fields[1], fields[0]
    inline = rng.random() < .45
    body = "".join(f"<div class=f><div class=l>{a}</div><div class=v>{b}</div></div>" for a, b in fields)
    blur = rng.uniform(7, 10) if r["case"] == "unreadable" else rng.choice([0, 0, 0, .3, .5])
    tilt = rng.choice([0, 0, 0, rng.uniform(-1.5, 1.5)])
    return f"""<html dir={'rtl' if ar else 'ltr'}><style>
*{{box-sizing:border-box;margin:0}} body{{background:{bg};width:390px;font-family:{rng.choice(['-apple-system', 'Helvetica Neue', 'Arial'])},'Geeza Pro',sans-serif;color:{fg}}}
#r{{position:relative;width:390px;background:{bg};overflow:hidden}}
#c{{filter:blur({blur:.2f}px);transform:rotate({tilt:.2f}deg);padding:26px 24px 34px}}
.m{{width:64px;height:64px;border-radius:50%;background:{color};color:#fff;font-size:34px;display:grid;place-items:center;margin:14px auto}}
h1{{font-size:21px;text-align:center}} .al{{text-align:center;color:{muted};font-size:14px;margin-top:18px}}
.a{{text-align:center;font-size:{rng.choice([32, 36, 40])}px;font-weight:700;color:{accent};margin:4px 0 20px}}
.f{{border-top:1px solid {muted}44;padding:13px 0;{'display:flex;justify-content:space-between;gap:20px' if inline else ''}}}
.l{{color:{muted};font-size:14px}} .v{{font-size:16px;font-weight:600;line-height:1.5;{'text-align:end' if inline else 'margin-top:3px'}}}
.b{{background:#b3261e;color:#fff;font:700 13px Arial;text-align:center;padding:8px;direction:ltr}}
.w{{position:absolute;inset:0;display:grid;place-items:center;font:800 88px Arial;color:#b3261e;opacity:.10;transform:rotate(-35deg);pointer-events:none}}
</style><div id=r><div class=b>DEMO - NOT A REAL TRANSFER</div><div id=c><div class=m>{mark}</div><h1>{title}</h1>
<div class=al>{t['amount']}</div><div class=a><bdi>{amount}</bdi></div>{body}</div><div class=b>SYNTHETIC SAMPLE {r['order_id']}</div><div class=w>DEMO</div></div></html>"""


def sms(r):
    when = datetime.fromisoformat(r["transfer_datetime"])
    return (f"تم استلام تحويل لحظي بمبلغ {r['amount_egp']:.2f} جم من {r['sender_name'].upper()} D**** "
            f"رقم مرجعي {r['reference']} بتاريخ {when:%d/%m/%Y %H:%M}")


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def main(limit=None):
    rng = random.Random(2026)
    rows = make_rows(rng)
    (ROOT / "images").mkdir(parents=True, exist_ok=True)
    received = [{"received_at": r["transfer_datetime"], "reference": r["reference"], "amount_egp": r["amount_egp"], "sms_text": sms(r)}
                for r in rows if r["case"] in ("valid", "low_amount", "old_date")]
    cards = [{"order_id": f"DS-C{i:03d}", "gateway_reference": f"CARD-DEMO-{rng.randrange(10**8):08d}",
              "amount_egp": rng.choice([1250, 1850, 2450]), "status": "paid" if i % 5 else "declined"} for i in range(1, CARDS + 1)]
    write_csv(ROOT / "labels.csv", rows)
    write_csv(ROOT / "bank_sms.csv", received)
    write_csv(ROOT / "card_payments.csv", cards)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        pages = {s: browser.new_context(device_scale_factor=s, viewport={"width": 390, "height": 800}).new_page() for s in (1.5, 2)}
        for r in rows[:limit]:
            page = pages[rng.choice([1.5, 2, 2])]
            page.set_content(receipt_html(r, rng))
            page.locator("#r").screenshot(path=ROOT / r["file"], type="jpeg", quality=rng.choice([45, 60, 75, 90]))
        browser.close()
    print(f"{len(rows[:limit])} receipts, {len(received)} bank messages, {len(cards)} card payments")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else None)
