"""Every order in the shop's Google Sheet, and the day's Excel file on Telegram. Nothing here reaches the internet."""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app import sheet
from app.config import CAIRO
from app.db import utcnow
from app.main import create_app
from app.notifier import Notifier, UnavailableSender
from app.settlement import record_transfer, settle

from .conftest import new_bound_order

URL = "https://script.google.com/macros/s/AKfycb-made_up/exec"
PAID_AT = "وقت الدفع"


class FileSender:
    def __init__(self):
        self.files, self.sent, self.fail = [], [], False

    async def send(self, chat_id, text, reply_markup=None):
        self.sent.append((chat_id, text))
        return 1

    async def send_file(self, chat_id, data, name, caption):
        if self.fail:
            raise ConnectionError("made-up outage")
        self.files.append((chat_id, data, name, caption))


class PretendGoogle:
    """Answers as the script does; Google sends the answer through a second address."""

    def __init__(self):
        self.calls, self.down, self.page = [], False, None

    def __call__(self, request):
        if self.down:
            raise httpx.ConnectError("made-up outage")
        if request.method == "GET":
            return httpx.Response(200, text=self.page or json.dumps({"ok": True}))
        self.calls.append(json.loads(request.content))
        return httpx.Response(302, headers={"Location": "https://script.googleusercontent.com/macros/echo?x=1"})

    @property
    def rows(self):
        return [row for call in self.calls for row in call["rows"]]


@pytest.fixture
def google(db):
    db.set_setting(sheet.URL_KEY, URL)
    return PretendGoogle()


def column(row, name):
    return row[list(sheet.COLUMNS).index(name)]


async def push(db, settings, google, notifier=None, now=None):
    return await sheet.push(db, settings, notifier or Notifier(db, FileSender()), now, httpx.MockTransport(google))


async def pay(db, settings, order, ref="123456789012", **more):
    settings.auto_confirm = settings.match_without_reference = True
    at = utcnow()
    record_transfer(db, reference=ref, amount_piastres=order["deposit_piastres"], received_at=at.isoformat(), sender_name=order["customer_name"])
    with db.transaction() as conn:
        conn.execute("UPDATE received_transfers SET order_id = ? WHERE reference_norm = ?", (order["id"], ref))
        conn.execute("UPDATE orders SET status = 'CONFIRMED', confirmed_at = ? WHERE id = ?", (at.isoformat(timespec="seconds"), order["id"]))
    return at


async def test_an_order_goes_to_the_sheet_once_and_again_when_it_is_paid(db, settings, google):
    order = new_bound_order(db, settings)
    await push(db, settings, google)
    await push(db, settings, google)
    (row,) = google.rows  # nothing changed, so nothing was sent again
    assert row[0] == order["order_number"] and column(row, "الاسم") == order["customer_name"] and column(row, "الموبايل") == order["phone"]
    assert re.fullmatch(r"20\d\d-\d\d-\d\d \d\d:\d\d", column(row, "وقت الطلب")) and column(row, PAID_AT) == ""
    at = await pay(db, settings, order)
    await push(db, settings, google)
    assert column(google.rows[1], PAID_AT) == f"{at.astimezone(CAIRO):%Y-%m-%d %H:%M}" and column(google.rows[1], "رقم العملية") == "123456789012"
    assert column(google.rows[1], "الحالة") == "مؤكد" and column(google.rows[1], "المدفوع") == order["deposit_piastres"] / 100
    assert len(google.rows) == 2 and google.calls[0]["key"] == sheet.key(db)


async def test_orders_wait_while_google_is_down(db, settings, google):
    new_bound_order(db, settings)
    google.down = True
    assert await push(db, settings, google) is False
    google.down = False
    assert await push(db, settings, google) is True and len(google.rows) == 1


async def test_a_page_instead_of_the_scripts_answer_is_not_success(db, settings, google):
    """Google answers 200 with a sign-in page when the script was not opened to everybody."""
    new_bound_order(db, settings)
    google.page = "<html>Sign in</html>"
    assert await push(db, settings, google) is False
    google.page = None
    await push(db, settings, google)
    assert len(google.calls) == 2


async def test_staff_hear_once_when_the_sheet_stays_broken(db, settings, google):
    settings.staff_chat_id = 999
    sender = FileSender()
    new_bound_order(db, settings)
    google.down = True
    for minutes in (0, 5, 40, 41, 50):
        await push(db, settings, google, Notifier(db, sender), utcnow() + timedelta(minutes=minutes))
    assert len(sender.sent) == 1 and sender.sent[0][0] == 999


async def test_a_new_sheet_gets_every_order(db, settings, google):
    new_bound_order(db, settings)
    await push(db, settings, google)
    db.set_setting(sheet.URL_KEY, URL.replace("made_up", "another"))
    await push(db, settings, google)
    assert len(google.rows) == 2


async def test_without_a_sheet_nothing_is_sent(db, settings):
    new_bound_order(db, settings)
    google = PretendGoogle()
    assert await push(db, settings, google) is None and not google.calls


def test_the_file_opens_in_excel_and_text_stays_text(db, settings):
    order = new_bound_order(db, settings)
    with db.transaction() as conn:
        conn.execute("UPDATE orders SET customer_name = '=HYPERLINK(\"http://bad\")', address = 'شارع\x0b 5' WHERE id = ?", (order["id"],))
    book = load_workbook(io.BytesIO(sheet.excel(db, settings, utcnow().astimezone(CAIRO).date())))
    today, everything = book.worksheets
    assert [c.value for c in today[1]] == list(sheet.COLUMNS) and today.sheet_view.rightToLeft
    name, phone = today.cell(2, 1 + list(sheet.COLUMNS).index("الاسم")), today.cell(2, 1 + list(sheet.COLUMNS).index("الموبايل"))
    assert name.data_type == "s" and name.value.startswith("=") and phone.value == order["phone"]
    assert isinstance(today.cell(2, 2).value, datetime) and everything.max_row == 2


async def test_the_day_file_comes_once_after_midnight_and_covers_the_whole_day(db, settings):
    settings.staff_chat_id = 999
    order, sender = new_bound_order(db, settings), FileSender()
    notifier = Notifier(db, sender)
    await sheet.send_day(db, settings, notifier, utcnow())  # yesterday: the shop had no orders then
    assert not sender.files
    tomorrow = (utcnow().astimezone(CAIRO) + timedelta(days=1)).replace(hour=0, minute=0, second=30)
    sender.fail = True
    await sheet.send_day(db, settings, notifier, tomorrow)
    sender.fail = False
    await sheet.send_day(db, settings, notifier, tomorrow + timedelta(minutes=10))
    await sheet.send_day(db, settings, notifier, tomorrow + timedelta(minutes=20))
    ((chat, data, name, caption),) = sender.files
    assert chat == 999 and name.endswith(f"{tomorrow - timedelta(days=1):%Y-%m-%d}.xlsx") and "1" in caption
    assert load_workbook(io.BytesIO(data)).worksheets[0].cell(2, 1).value == order["order_number"]


async def test_no_file_without_a_staff_chat_or_telegram(db, settings):
    new_bound_order(db, settings)
    later = utcnow() + timedelta(days=1)
    sender = FileSender()
    await sheet.send_day(db, settings, Notifier(db, sender), later)
    settings.staff_chat_id = 999
    await sheet.send_day(db, settings, Notifier(db, UnavailableSender()), later)
    assert not sender.files


@pytest.fixture
def staff(settings):
    settings.admin_password = "a-long-password"
    with TestClient(create_app(settings, start_telegram=False)) as web:
        csrf = re.search(r'name="csrf" value="([^"]+)"', web.get("/admin/login").text)[1]
        web.post("/admin/login", data={"password": "a-long-password", "csrf": csrf})
        web.csrf = re.search(r'name="csrf" value="([^"]+)"', web.get("/admin").text)[1]
        yield web


def test_the_page_gives_the_script_and_accepts_only_googles_address(staff, db, monkeypatch):
    page = staff.get("/admin/sheet")
    assert page.status_code == 200 and sheet.key(db) in page.text and "doPost" in page.text
    google = PretendGoogle()
    monkeypatch.setattr(sheet, "transport", httpx.MockTransport(google))
    for bad in ("http://script.google.com/macros/s/x/exec", "https://script.google.com.evil.example/macros/s/x/exec", "https://169.254.169.254/exec",
                "https://script.google.com/macros/s/x/dev"):
        staff.post("/admin/sheet", data={"url": bad, "csrf": staff.csrf})
        assert not db.get_setting(sheet.URL_KEY)
    staff.post("/admin/sheet", data={"url": f" {URL} ", "csrf": staff.csrf})
    assert db.get_setting(sheet.URL_KEY) == URL and len(google.calls) == 1


def test_a_sheet_that_does_not_answer_is_not_saved(staff, db, monkeypatch):
    google = PretendGoogle()
    google.page = "<html>Sign in</html>"
    monkeypatch.setattr(sheet, "transport", httpx.MockTransport(google))
    staff.post("/admin/sheet", data={"url": URL, "csrf": staff.csrf})
    assert not db.get_setting(sheet.URL_KEY)


def test_the_file_can_be_taken_from_the_page_by_staff_only(staff, settings, db):
    new_bound_order(db, settings)
    answer = staff.get("/admin/orders.xlsx")
    assert answer.content[:2] == b"PK" and "attachment" in answer.headers["content-disposition"]
    staff.cookies.clear()
    assert staff.get("/admin/orders.xlsx", follow_redirects=False).status_code == 303
    assert staff.get("/admin/sheet", follow_redirects=False).status_code == 303


def test_the_script_itself_updates_rows_and_refuses_strangers(db):
    """Runs the real script with a small stand-in for Google's spreadsheet."""
    if not shutil.which("node"):
        pytest.skip("needs node")
    program = """
const cells = []; let made = 0;
const sheet = { getLastRow: () => cells.length, setFrozenRows(){}, setRightToLeft(){},
  getRange(r, c, n = 1, m = 1) { return { setNumberFormats(){ return this }, setFontWeight(){ return this },
    getValues: () => cells.slice(r-1, r-1+n).map(x => x.slice(c-1, c-1+m)),
    setValues(v) { v.forEach((row, i) => { cells[r-1+i] = row.slice() }); return this } } } };
const SpreadsheetApp = { getActiveSpreadsheet: () => ({ getSheetByName: () => made ? sheet : null, insertSheet: () => { made = 1; return sheet } }) };
const LockService = { getScriptLock: () => ({ waitLock(){}, releaseLock(){} }) };
const ContentService = { MimeType: { JSON: 1 }, createTextOutput: t => ({ setMimeType: () => t }) };
""" + sheet.script(db) + """
const post = body => JSON.parse(doPost({ postData: { contents: JSON.stringify(body) } }));
const key = KEY, header = ['n', 'name'];
const out = [post({ key: 'wrong', header, rows: [['A', 'x']] }), cells.length, post({ key, header, rows: [['A', 'x'], ['B', '=1+1']] }),
  post({ key, header, rows: [['A', 'paid'], ['C', 'z']] }), post({ key, header, rows: [] })];
console.log(JSON.stringify({ out, cells }));
"""
    done = json.loads(subprocess.run(["node", "-e", program], capture_output=True, text=True, check=True).stdout)
    assert done["out"][0]["ok"] is False and done["out"][1] == 0 and all(o["ok"] for o in done["out"][2:])
    assert done["cells"] == [["n", "name"], ["A", "paid"], ["B", "'=1+1"], ["C", "z"]]
