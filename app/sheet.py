"""Every order as one row: at once in the shop's Google Sheet, and once a day as an Excel file on Telegram.

The Google side is a small script that the shop's owner pastes into their own sheet from the page /admin/sheet. It needs no
Google Cloud project. The app sends it the rows that changed; a row that did not arrive is sent again a minute later.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import re
import secrets
import sqlite3
from datetime import date, datetime, time, timedelta, timezone

import httpx
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties

from . import messages_ar as M
from . import orders as O
from .config import CAIRO, Settings
from .db import Database, on_whatsapp, parse_iso, utcnow
from .notifier import Notifier, UnavailableSender
from .settlement import NO_NUMBER
from .states import STATUS_LABELS_AR, OrderStatus

log = logging.getLogger(__name__)
URL_KEY, SECRET_KEY, BROKEN_KEY, DAY_KEY = "sheet_url", "sheet_key", "sheet_broken_since", "sheet_day_sent"
ADDRESS = re.compile(r"https://script\.google\.com/(?:a/macros/[\w.-]+|macros)/s/[\w-]+/exec")
AT_ONCE = 200
TELL_AFTER = timedelta(minutes=30)
LOOK_BACK = timedelta(days=3)
transport: httpx.AsyncBaseTransport | None = None  # replaced in tests

COLUMNS = {  # name: width in Excel
    "رقم الطلب": 17, "وقت الطلب": 17, "الاسم": 22, "الموبايل": 14, "العنوان": 34, "المنتجات": 34, "الإجمالي": 10, "العربون": 10, "المدفوع": 10,
    "وقت الدفع": 17, "وقت التأكيد": 17, "رقم العملية": 20, "اسم المحوّل": 22, "الباقي": 10, "الحالة": 22, "اتأكد إزاي": 12, "منين": 11}
TIMES = ("وقت الطلب", "وقت الدفع", "وقت التأكيد")
AS_TEXT = ("رقم الطلب", "الموبايل", "رقم العملية")


def key(db: Database) -> str:
    """The word that proves to the script that the rows come from this shop."""
    if not db.get_setting(SECRET_KEY):
        db.set_setting(SECRET_KEY, secrets.token_urlsafe(32))
    return db.get_setting(SECRET_KEY)


def _local(value: str | None) -> datetime | None:
    return parse_iso(value).astimezone(CAIRO).replace(tzinfo=None, second=0, microsecond=0) if value else None


def _row(db: Database, order: sqlite3.Row) -> dict:
    transfers = db.all("SELECT * FROM received_transfers WHERE order_id = ? ORDER BY received_at, id", (order["id"],))
    binding = O.get_binding(db, order["id"])
    confirmed = db.one("SELECT actor FROM audit_events WHERE order_id = ? AND event_type = 'payment_confirmed' ORDER BY id DESC LIMIT 1", (order["id"],))
    paid = sum(t["amount_piastres"] for t in transfers)
    left = O.left_to_collect(db, order) if order["status"] == OrderStatus.CONFIRMED else max(order["total_piastres"] - paid, 0)
    values = [
        order["order_number"], _local(order["created_at"]), order["customer_name"], order["phone"], order["address"],
        "، ".join(f"{i['name']} × {i['quantity']}" for i in O.get_items(db, order["id"])),
        order["total_piastres"] / 100, order["deposit_piastres"] / 100, paid / 100,
        _local(transfers[-1]["received_at"]) if transfers else None, _local(order["confirmed_at"]),
        ", ".join(t["reference_norm"] for t in transfers if not t["reference_norm"].startswith(NO_NUMBER)),
        ", ".join(dict.fromkeys(t["sender_name"] for t in transfers if t["sender_name"])),
        0 if order["status"] == OrderStatus.CANCELLED else left / 100, STATUS_LABELS_AR[OrderStatus(order["status"])],
        "" if not confirmed or not order["confirmed_at"] else "لوحده" if confirmed["actor"] == "system" else "موظف",
        "" if not binding else "واتساب" if on_whatsapp(binding["chat_id"]) else "تيليجرام"]
    return dict(zip(COLUMNS, values, strict=True))


# ------------------------------------------------------------------ Excel

def _fill(page, rows: list[dict]) -> None:
    page.sheet_view.rightToLeft = True
    page.freeze_panes = "B2"
    page.append(list(COLUMNS))
    for n, width in enumerate(COLUMNS.values(), 1):
        page.cell(1, n).font = Font(name="Arial", bold=True)
        page.column_dimensions[get_column_letter(n)].width = width
    for r, row in enumerate(rows, 2):
        for c, (name, value) in enumerate(row.items(), 1):
            cell = page.cell(r, c, ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value)
            cell.font = Font(name="Arial")
            if isinstance(value, str):
                cell.data_type = "s"  # a name that begins with = must not become a formula
                cell.number_format = "@"
            elif name in TIMES:
                cell.number_format = "yyyy-mm-dd hh:mm"
            else:
                cell.number_format = "#,##0.##"
    page.auto_filter.ref = page.dimensions
    page.page_setup.orientation, page.page_setup.fitToHeight, page.sheet_properties.pageSetUpPr = "landscape", 0, PageSetupProperties(fitToPage=True)


def _of_day(row: dict, day: date) -> bool:
    return any(row[name] and row[name].date() == day for name in TIMES)


def excel(db: Database, settings: Settings, day: date) -> bytes:
    """Two pages: what was ordered or paid on that day, and every order so far."""
    rows = [_row(db, o) for o in db.all("SELECT * FROM orders ORDER BY id")]
    book = Workbook()
    book.active.title = f"يوم {day:%Y-%m-%d}"
    _fill(book.active, [r for r in rows if _of_day(r, day)])
    _fill(book.create_sheet("كل الطلبات"), rows)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _caption(db: Database, settings: Settings, day: date) -> str:
    start = datetime.combine(day, time(), CAIRO).astimezone(timezone.utc)
    end = datetime.combine(day + timedelta(days=1), time(), CAIRO).astimezone(timezone.utc)
    between = tuple(t.isoformat(timespec="seconds") for t in (start, end))
    ordered = db.one("SELECT COUNT(*) AS n FROM orders WHERE created_at >= ? AND created_at < ?", between)["n"]
    confirmed = db.one("SELECT COUNT(*) AS n FROM orders WHERE confirmed_at >= ? AND confirmed_at < ? AND status = 'CONFIRMED'", between)["n"]
    return M.DAY_FILE.format(shop=settings.shop.name, day=f"{day:%Y-%m-%d}", ordered=ordered, confirmed=confirmed)


async def send_day(db: Database, settings: Settings, notifier: Notifier, now: datetime | None = None) -> bool:
    """Just after midnight, so that the file has the whole day. When the program was off at midnight, as soon as it is back."""
    local = (now or utcnow()).astimezone(CAIRO)
    day = local.date() - timedelta(days=1)
    if not settings.staff_chat_id or isinstance(notifier.sender, UnavailableSender) or db.get_setting(DAY_KEY, "") >= f"{day}":
        return False
    midnight = datetime.combine(local.date(), time(), CAIRO).astimezone(timezone.utc).isoformat(timespec="seconds")
    if not db.one("SELECT 1 FROM orders WHERE created_at < ? LIMIT 1", (midnight,)):
        return False
    try:
        file = await asyncio.to_thread(excel, db, settings, day)
        await notifier.sender.send_file(settings.staff_chat_id, file, f"{settings.shop.slug}-{day}.xlsx", _caption(db, settings, day))
    except Exception as exc:  # noqa: BLE001 - tried again a minute later
        log.warning("The day's file was not sent (%s)", type(exc).__name__)
        return False
    db.set_setting(DAY_KEY, f"{day}")
    return True


# ------------------------------------------------------------------ Google Sheet

SCRIPT = """/** @OnlyCurrentDoc */
const KEY = '%KEY%';
const PAGE = 'الطلبات';

function doPost(e) {
  const answer = (o) => ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
  let sent;
  try { sent = JSON.parse(e.postData.contents); } catch (error) { return answer({ ok: false }); }
  if (sent.key !== KEY) return answer({ ok: false });
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    const file = SpreadsheetApp.getActiveSpreadsheet();
    let page = file.getSheetByName(PAGE);
    if (!page) {
      page = file.insertSheet(PAGE);
      page.setRightToLeft(true);
    }
    const width = sent.header.length;
    page.getRange(1, 1, 1, width).setValues([sent.header]).setFontWeight('bold');
    page.setFrozenRows(1);
    const last = page.getLastRow();
    const place = {};
    if (last > 1) page.getRange(2, 1, last - 1, 1).getValues().forEach((row, i) => { place[row[0]] = i + 2; });
    let next = Math.max(last, 1) + 1;
    sent.rows.forEach((row) => {
      const at = place[row[0]] || next++;
      place[row[0]] = at;
      const formats = row.map((v, i) => (sent.text || []).includes(i) ? '@' : (sent.times || []).includes(i) ? 'yyyy-mm-dd hh:mm' : 'General');
      const safe = row.map((v) => (typeof v === 'string' && /^[=+\\-@']/.test(v)) ? "'" + v : v);
      const cells = page.getRange(at, 1, 1, width);
      cells.setNumberFormats([formats]);
      cells.setValues([safe]);
    });
    return answer({ ok: true });
  } finally {
    lock.releaseLock();
  }
}
"""


def script(db: Database) -> str:
    return SCRIPT.replace("%KEY%", key(db))


def _plain(row: dict) -> list:
    return [f"{v:%Y-%m-%d %H:%M}" if isinstance(v, datetime) else "" if v is None else v for v in row.values()]


async def _post(db: Database, url: str, rows: list[list], via: httpx.AsyncBaseTransport | None) -> bool:
    names = list(COLUMNS)
    body = {"key": key(db), "header": names, "rows": rows, "text": [names.index(n) for n in AS_TEXT], "times": [names.index(n) for n in TIMES]}
    try:
        # Google runs the script, then sends us to a second address for its answer.
        async with httpx.AsyncClient(timeout=60, follow_redirects=True, transport=via or transport) as client:
            answer = (await client.post(url, json=body)).json()
        return isinstance(answer, dict) and answer.get("ok") is True
    except (httpx.HTTPError, ValueError) as exc:  # ValueError: a page, for example Google's sign-in, instead of the answer
        log.warning("The Google Sheet did not answer (%s)", type(exc).__name__)
        return False


async def connect(db: Database, url: str) -> bool:
    """Saves the address when the script behind it answers."""
    url = url.strip()
    if not ADDRESS.fullmatch(url) or not await _post(db, url, [], None):
        return False
    db.set_setting(URL_KEY, url)
    db.set_setting(BROKEN_KEY, "")
    return True


def _changed(db: Database, url: str, now: datetime) -> list[tuple[int, str, list]]:
    """Orders that are new to this sheet or differ from what it has. Old finished ones are not looked at every minute."""
    here = hashlib.sha256(url.encode()).hexdigest()[:12] + ":"
    since = (now - LOOK_BACK).isoformat(timespec="seconds")
    found = []
    for order in db.all("SELECT o.*, s.mark FROM orders o LEFT JOIN sheet_rows s ON s.order_id = o.id "
                        "WHERE s.mark IS NULL OR substr(s.mark, 1, ?) != ? OR o.updated_at >= ? OR o.status NOT IN (?, ?) ORDER BY o.id",
                        (len(here), here, since, str(OrderStatus.CONFIRMED), str(OrderStatus.CANCELLED))):
        row = _plain(_row(db, order))
        mark = here + hashlib.sha256(json.dumps(row, ensure_ascii=False).encode()).hexdigest()
        if order["mark"] != mark:
            found.append((order["id"], mark, row))
    return found


async def push(db: Database, settings: Settings, notifier: Notifier, now: datetime | None = None,
               via: httpx.AsyncBaseTransport | None = None) -> bool | None:
    """Sends the rows that changed since they were last accepted. None when there is no sheet."""
    url = db.get_setting(URL_KEY, "")
    if not url:
        return None
    changed = await asyncio.to_thread(_changed, db, url, now or utcnow())
    for start in range(0, len(changed), AT_ONCE):
        part = changed[start:start + AT_ONCE]
        if not await _post(db, url, [row for _, _, row in part], via):
            await _tell_broken(db, settings, notifier, now or utcnow())
            return False
        with db.transaction() as conn:
            conn.executemany("INSERT INTO sheet_rows(order_id, mark) SELECT ?, ? WHERE EXISTS (SELECT 1 FROM orders WHERE id = ?) "
                             "ON CONFLICT(order_id) DO UPDATE SET mark = excluded.mark", [(i, mark, i) for i, mark, _ in part])
    if db.get_setting(BROKEN_KEY, ""):
        db.set_setting(BROKEN_KEY, "")
    return True


async def _tell_broken(db: Database, settings: Settings, notifier: Notifier, now: datetime) -> None:
    since = db.get_setting(BROKEN_KEY, "")
    if not since:
        db.set_setting(BROKEN_KEY, now.isoformat(timespec="seconds"))
    elif now - parse_iso(since) >= TELL_AFTER and settings.staff_chat_id:
        await notifier.notify(None, settings.staff_chat_id, "staff_alert", M.SHEET_SILENT, dedupe_key=f"sheet_silent:{since}")
