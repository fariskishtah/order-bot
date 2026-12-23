"""Demo data: synthetic screenshot fixtures, seed records, and a scoped reset.

Everything here is fictional. Reset touches only rows marked is_demo=1 and the
upload files those rows reference.
"""

from __future__ import annotations

import hashlib
import io
import secrets
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .analysis.simulation import SCENARIO_SETTING_KEY, SEEDED_REUSED_REFERENCE
from .config import CAIRO, Settings
from .db import Database, add_audit, now_iso, utcnow
from .orders import create_order
from .rules import normalize_reference
from .states import OrderStatus

FIXTURE_SPECS = {
    "00_seed_prior_transfer.png": dict(amount="100.00 EGP", to="scentmaison.demo@instapay", ref=SEEDED_REUSED_REFERENCE),
    "01_matching_transfer.png": dict(amount="100.00 EGP", to="scentmaison.demo@instapay", ref="IPN-SIM-(random)"),
    "02_amount_below_deposit.png": dict(amount="50.00 EGP", to="scentmaison.demo@instapay", ref="IPN-SIM-(random)"),
    "03_wrong_recipient.png": dict(amount="100.00 EGP", to="perfume.outlet.eg@instapay", ref="IPN-SIM-(random)"),
    "04_unreadable.png": dict(amount="100.00 EGP", to="scentmaison.demo@instapay", ref="IPN-SIM-000000", blur=True),
    "05_reused_reference.png": dict(amount="100.00 EGP", to="scentmaison.demo@instapay", ref=SEEDED_REUSED_REFERENCE),
}


def _font(size: int) -> ImageFont.ImageFont:
    return ImageFont.load_default(size=size)


def render_fixture(path: Path, amount: str, to: str, ref: str, blur: bool = False, nonce: str = "",
                   caption: str = "") -> None:
    w, h = 720, 1280
    img = Image.new("RGB", (w, h), "#f4f1ea")
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 150], fill="#2a2620")
    d.text((40, 45), "InstaPay-style receipt (SYNTHETIC)", fill="#e8d9b0", font=_font(34))
    d.text((40, 95), "Generated for the Scent Maison demo", fill="#bfb6a3", font=_font(24))
    d.ellipse([w // 2 - 70, 200, w // 2 + 70, 340], fill="#3f8f5a")
    d.text((w // 2 - 26, 228), "OK", fill="white", font=_font(60))
    d.text((60, 380), "Transfer successful (demo)", fill="#2a2620", font=_font(40))
    rows = [("Amount", amount), ("To", to), ("From", "demo.customer@instapay"),
            ("Reference", ref), ("Date", "-- demo, not a real date --")]
    y = 480
    for label, value in rows:
        d.text((60, y), label, fill="#7a7265", font=_font(26))
        d.text((60, y + 34), value, fill="#2a2620", font=_font(34))
        d.line([60, y + 88, w - 60, y + 88], fill="#d9d2c3", width=2)
        y += 110
    footer = " · ".join(x for x in (f"fixture: {caption}" if caption else "", f"variant {nonce}" if nonce else "") if x)
    if footer:
        d.text((60, h - 100), footer, fill="#9a927f", font=_font(22))
    # Diagonal watermark
    wm_font = _font(64)
    wm_text = "DEMO - NOT A REAL TRANSFER"
    tw = int(ImageDraw.Draw(img).textlength(wm_text, font=wm_font))
    mark = Image.new("RGBA", (tw + 40, 110), (0, 0, 0, 0))
    ImageDraw.Draw(mark).text((20, 15), wm_text, fill=(190, 30, 30, 140), font=wm_font)
    mark = mark.rotate(58, expand=True)
    img.paste(mark, ((w - mark.width) // 2, (h - mark.height) // 2 + 60), mark)
    d = ImageDraw.Draw(img)
    d.rectangle([0, h - 60, w, h], fill="#b3261e")
    d.text((40, h - 48), "DEMO - NOT A REAL TRANSFER", fill="white", font=_font(32))
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(14))
        d = ImageDraw.Draw(img)
        d.rectangle([0, h - 60, w, h], fill="#b3261e")
        d.text((40, h - 48), "DEMO - NOT A REAL TRANSFER", fill="white", font=_font(32))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG", optimize=True)


def make_fixtures(settings: Settings, fresh_variants: bool = False) -> list[Path]:
    """Write synthetic screenshots. fresh_variants=True adds a random marker so image hashes change."""
    out = []
    for name, spec in FIXTURE_SPECS.items():
        nonce = secrets.token_hex(3) if fresh_variants and not name.startswith("00_") else ""
        path = settings.fixtures_dir / name
        render_fixture(path, nonce=nonce, caption=name.removesuffix('.png'), **spec)
        out.append(path)
    return out


def _screen_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    for file, index in (("/System/Library/Fonts/HelveticaNeue.ttc", 1 if bold else 0),):
        try:
            return ImageFont.truetype(file, size, index=index)
        except OSError:
            pass
    return _font(size)


def draw_transfer_screen(amount: str, to: str, ref: str, date: str, clock: str, shift: tuple[int, int] = (100, 120)) -> bytes:
    """Laid out like a payment app's success screen. DEMO is printed across every value and there is no app logo:
    without them this would be a forged receipt."""
    w, h = 1080, 2100
    img = Image.new("RGB", (w, h), "#ffffff")
    d = ImageDraw.Draw(img)
    for y in range(h):
        d.line([0, y, w, y], fill=(255 - 7 * y // h, 255 - 9 * y // h, 255))
    ink, grey, orange, purple = "#17171c", "#8d8d98", "#ee6a35", "#5a1fb8"

    def middle(y, text, size, colour=ink, bold=False):
        d.text((w / 2, y), text, fill=colour, font=_screen_font(size, bold), anchor="mm")
    d.text((90, 70), clock, fill=ink, font=_screen_font(44, True), anchor="lm")
    d.rounded_rectangle([w - 160, 52, w - 92, 86], 10, outline=ink, width=4)
    d.rectangle([w - 153, 59, w - 114, 79], fill=ink)
    middle(190, "Approved Transaction", 40, bold=True)
    d.ellipse([w / 2 - 150, 290, w / 2 + 150, 590], fill="#d9f5e3")
    d.ellipse([w / 2 - 115, 325, w / 2 + 115, 555], fill="#35c46f")
    d.line([w / 2 - 52, 442, w / 2 - 14, 482, w / 2 + 58, 400], fill="white", width=24, joint="curve")
    middle(690, "Your transaction was successful", 42)
    number, unit = _screen_font(112, True), _screen_font(72, True)
    left = (w - d.textlength(amount, font=number) - 26 - d.textlength("EGP", font=unit)) / 2
    d.text((left, 850), amount, fill=ink, font=number, anchor="ls")
    d.text((left + d.textlength(amount, font=number) + 26, 850), "EGP", fill=orange, font=unit, anchor="ls")
    middle(905, "Transfer Amount", 34, grey)
    d.rounded_rectangle([60, 980, w - 60, 1360], 34, fill="white", outline="#ebebf2", width=3)
    d.line([60, 1170, w - 60, 1170], fill="#ebebf2", width=3)
    for y, label, value in ((1010, "From", "demo.customer@instapay"), (1200, "To", to)):
        d.text((120, y), label, fill=grey, font=_screen_font(40))
        d.text((120, y + 56), value, fill=ink, font=_screen_font(44, True))
    d.rounded_rectangle([60, 1410, w - 60, 1640], 34, fill="white", outline="#ebebf2", width=3)
    for y, label, value in ((1470, "Reference", ref), (1580, "Date", date)):
        d.text((120, y), label, fill=grey, font=_screen_font(38), anchor="lm")
        d.text((w - 120, y), value, fill=ink, font=_screen_font(40, True), anchor="rm")
    d.rounded_rectangle([60, 1840, w - 60, 1970], 30, fill=purple)
    middle(1905, "Home", 46, "white", True)
    middle(1745, "DEMO, not a real transfer", 40, "#c23b33", True)

    # `shift` keeps the marks off the small From/To labels, which the reader needs; they still cross the values
    layer = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0))
    pen, stamp = ImageDraw.Draw(layer), _screen_font(92, True)
    for row, y in enumerate(range(0, h * 2, 200)):
        for x in range(-(row % 2) * 220, w * 2, 440):
            pen.text((x, y), "DEMO", fill=(215, 40, 40, 46), font=stamp)
    layer = layer.rotate(28, resample=Image.Resampling.BICUBIC).crop((w // 2 + shift[0], h // 2 + shift[1], w // 2 + w + shift[0], h // 2 + h + shift[1]))
    img.paste(layer, (0, 0), layer)
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


RECEIPT_KINDS = ("good", "low", "other", "old")


def demo_receipt(settings: Settings, kind: str) -> tuple[bytes, dict]:
    """A made-up receipt dated now ("old": two days ago at 10:00), and the bank message that would come with it. For showing a demo shop to someone."""
    now = datetime.now(CAIRO).replace(second=0, microsecond=0)
    if kind == "old":
        now = (now - timedelta(days=2)).replace(hour=10, minute=0)
    amount = settings.shop.deposit_piastres // 100 if kind != "low" else settings.shop.deposit_piastres // 200
    reference = str(secrets.choice(range(10**11, 10**12)))
    picture = draw_transfer_screen(f"{amount:,}", "perfume.outlet.eg@instapay" if kind == "other" else settings.shop.accounts[0],
                                   reference, f"{now:%d %b %Y %I:%M %p}", f"{now.hour % 12 or 12}:{now:%M}")
    return picture, {"kind": kind, "reference": reference, "at": now.isoformat(), "sms": (
        f"تم استلام تحويل لحظي بمبلغ {amount:.2f} جم من DEMO CUSTOMER رقم مرجعي {reference} بتاريخ {now:%d/%m/%Y %H:%M}")}


SEED_MARKER = "seed_v1"


def seed(db: Database, settings: Settings) -> list[str]:
    """Idempotent. Creates fictional orders, including a confirmed one whose proof uses
    the reference that the 'reused reference' scenario later reuses."""
    if db.get_setting(SEED_MARKER) == "done" and db.one("SELECT 1 FROM orders WHERE is_demo = 1 AND customer_name LIKE '%(بيانات تجريبية)%'"):
        return []
    fixture = settings.fixtures_dir / "00_seed_prior_transfer.png"
    if not fixture.exists():
        make_fixtures(settings)
    created = []

    prior = create_order(db, settings, "منى السيد (بيانات تجريبية)", "01000000001", "١٢ شارع تجريبي، مصر الجديدة، القاهرة",
                         {"SM-ROSE-75": 1})
    data = fixture.read_bytes()
    stored = f"{secrets.token_hex(16)}.png"
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(fixture, settings.uploads_dir / stored)
    past = (utcnow() - timedelta(days=2)).isoformat(timespec="seconds")
    with db.transaction() as conn:
        conn.execute("UPDATE orders SET status=?, created_at=?, updated_at=?, confirmed_at=? WHERE id=?",
                     (str(OrderStatus.CONFIRMED), past, past, past, prior["id"]))
        cur = conn.execute(
            "INSERT INTO payment_proofs(order_id, stored_filename, media_type, size_bytes, sha256, analysis_mode, "
            "analysis_status, extraction_json, txn_ref_normalized, overall_result, review_status, reviewed_at, created_at) "
            "VALUES (?,?,?,?,?, 'seed', 'ok', ?, ?, 'match', 'ACCEPTED', ?, ?)",
            (prior["id"], stored, "image/png", len(data), hashlib.sha256(data).hexdigest(),
             '{"amount_egp": 100, "recipient": "scentmaison.demo@instapay", "transaction_reference": "%s", '
             '"transfer_datetime": null, "readable": true, "notes": ["Seed record"]}' % SEEDED_REUSED_REFERENCE,
             normalize_reference(SEEDED_REUSED_REFERENCE), past, past),
        )
        add_audit(conn, prior["id"], "system", "seeded_prior_confirmed_order", proof_id=cur.lastrowid,
                  reference=SEEDED_REUSED_REFERENCE)
    created.append(prior["order_number"])

    waiting = create_order(db, settings, "كريم عادل (بيانات تجريبية)", "01100000002", "٤ شارع تجريبي، سموحة، الإسكندرية",
                           {"SM-OUD-100": 1, "SM-NILE-50": 2})
    created.append(waiting["order_number"])
    db.set_setting(SEED_MARKER, "done")
    return created


def reset_demo(db: Database, settings: Settings) -> dict[str, int]:
    """Delete demo rows (is_demo = 1) and only the upload files they reference."""
    with db.transaction() as conn:
        files = [r["stored_filename"] for r in conn.execute(
            "SELECT p.stored_filename FROM payment_proofs p JOIN orders o ON o.id = p.order_id WHERE o.is_demo = 1")]
        orders = conn.execute("SELECT COUNT(*) FROM orders WHERE is_demo = 1").fetchone()[0]
        conn.execute("DELETE FROM orders WHERE is_demo = 1")  # cascades to items, bindings, proofs, checks, audit, notifications
        conn.execute("DELETE FROM telegram_customers WHERE active_order_id IS NULL")
        conn.execute("DELETE FROM demo_settings WHERE key IN (?, ?)", (SEED_MARKER, SCENARIO_SETTING_KEY))
        add_audit(conn, None, "staff", "demo_reset", orders_deleted=orders, files_deleted=len(files), at=now_iso())
    removed = 0
    uploads = settings.uploads_dir.resolve()
    for name in files:
        path = (settings.uploads_dir / name).resolve()
        if path.parent == uploads and path.is_file():
            path.unlink()
            removed += 1
    return {"orders": orders, "files": removed}
