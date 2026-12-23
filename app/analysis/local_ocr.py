"""LOCAL AI MODE: Apple's on-device Vision model reads the screenshot (macOS only).

Free, needs no key, and the image never leaves the Mac. `tools/ocr.swift` returns lines of
text with positions; this module finds the transfer fields in them. A field that cannot be
found stays null. The expected recipient is never used to fill in or correct a value.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unicodedata
from datetime import datetime
from pathlib import Path

from ..config import CAIRO, PROJECT_ROOT, Settings, need_reader
from .base import AnalysisContext, AnalysisResult, Extraction

SOURCE = PROJECT_ROOT / "tools" / "ocr.swift"
BINARY = PROJECT_ROOT / "data" / "bin" / "ocr"

MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
MONTHS |= {m: i for i, m in enumerate(
    "يناير فبراير مارس ابريل مايو يونيو يوليو اغسطس سبتمبر اكتوبر نوفمبر ديسمبر".split(), 1)}
_MONEY = re.compile(r"egp|ج\.?\s?م|جنيه", re.I)
_ADDRESS = re.compile(r"([\w][\w.\- ]*)@\s?(instapay)", re.I)
_LABELS = {
    "to": re.compile(r"^(to|recipient|إلى|الى|المستلم)\s*:?(\s*instapay)?$", re.I),  # the app shows "To  InstaPay"
    "from": re.compile(r"^(from|sender|من|الراسل)\s*:?(\s*instapay)?$", re.I),
    "reference": re.compile(r"reference|رقم المرجع|رقم مرجعي|رقم العملية", re.I),
    "amount": re.compile(r"^(amount|المبلغ)\s*:?$", re.I),
    "fee": re.compile(r"\bfee|رسوم", re.I),
}
_TOTAL = re.compile(r"^(total( amount)?|الإجمالي|الاجمالي|(إجمالي|اجمالي) المبلغ)\s*:?$", re.I)  # includes the sender's fee
_FAILED = re.compile(r"failed|declined|فشل|مرفوض", re.I)
_PENDING = re.compile(r"pending|processing|قيد|جاري", re.I)
_NOT_SENT = re.compile(r"^(send money|confirm)$", re.I)  # the screen before the customer presses Confirm
_SUCCESS = re.compile(r"approved transaction|success|completed|بنجاح|ناجح", re.I)
_PHONE = re.compile(r"^(?:\+20|0020|0)(1[0125]\d{8})$")


def clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬", "0123456789.,")).strip()


def parse_number(text: str) -> float | None:
    found = re.search(r"\d[\d.,]*", text)
    if not found:
        return None
    number = re.sub(r",(?=\d{3}(\D|$))", "", found.group().rstrip(".,")).replace(",", ".")
    try:
        return float(number)
    except ValueError:
        return None


def parse_date(text: str) -> datetime | None:
    """Finds the parts one by one: right-to-left lines come back in a scrambled order."""
    text = text.replace("أ", "ا")
    clock = re.search(r"(\d{1,2}):(\d{2})", text)
    if not clock:
        return None
    rest = text[:clock.start()] + " " + text[clock.end():]
    numeric = re.search(r"(\d{1,2})[/-](\d{1,2})[/-](20\d{2})", rest)
    year_first = re.search(r"(20\d{2})[/-](\d{1,2})[/-](\d{1,2})", rest)
    if year_first:
        year, month, day = map(int, year_first.groups())
    elif numeric:
        day, month, year = map(int, numeric.groups())
    else:
        month = next((n for name, n in MONTHS.items() if name in rest.lower()), None)
        year_found = re.search(r"20\d{2}", rest)
        if not month or not year_found:
            return None
        year = int(year_found.group())
        day_found = re.search(r"(?<!\d)\d{1,2}(?!\d)", rest[:year_found.start()] + " " + rest[year_found.end():])
        if not day_found:
            return None
        day = int(day_found.group())
    hour, minute = int(clock.group(1)), int(clock.group(2))
    pm = re.search(r"pm|(?<!\w)م(?!\w)|\d م|\dم", rest, re.I)
    am = re.search(r"am|(?<!\w)ص(?!\w)|\dص", rest, re.I)
    if pm and hour < 12:
        hour += 12
    elif am and not pm and hour == 12:
        hour = 0
    elif not (am or pm) and hour <= 12 and not (numeric or year_first):
        return None  # a 12-hour clock without am/pm is ambiguous
    try:
        return datetime(year, month, day, hour, minute, tzinfo=CAIRO)
    except ValueError:
        return None


def extract_fields(raw_lines: list[dict]) -> Extraction:
    lines = [{**l, "text": clean(l["text"]), "mid": l["y"] + l["h"] / 2} for l in raw_lines]
    labels = {key: next((l for l in lines if rx.search(l["text"])), None) for key, rx in _LABELS.items()}
    notes = []

    def belongs_to(line: dict) -> str | None:
        """The closest label at the same height as, or above, this line."""
        above = [(l["mid"], k) for k, l in labels.items() if l and l is not line and l["mid"] <= line["mid"] + 0.02]
        return max(above)[1] if above else None

    addresses = []  # top to bottom
    for l in sorted(lines, key=lambda l: l["mid"]):
        found = _ADDRESS.search(l["text"])
        if found:  # an address has no spaces, so a gap is a dot the reader missed
            addresses.append((re.sub(r"\s+", ".", found.group(1).strip()) + "@instapay", belongs_to(l)))
    # The reader often misses one of the two small labels. The first address under a label belongs
    # to it, so a second one belongs to the missing label. With neither label, do not guess.
    under_to = [a for a, owner in addresses if owner == "to"]
    under_from = [a for a, owner in addresses if owner == "from"]
    phones = [(l, "0" + m.group(1)) for l in lines if (m := _PHONE.match(re.sub(r"[\s-]", "", l["text"])))]
    recipient = None
    if under_to:
        recipient = under_to[0]
    elif len(addresses) == 2 and under_from:
        recipient = next((a for a, owner in addresses if owner != "from"), under_from[-1])
    if recipient is None:  # paid to a mobile number: a masked name, then the number
        under = [l for l in lines if belongs_to(l) == "to" and not _LABELS["to"].search(l["text"])]
        recipient = next((phone for l, phone in phones if l in under), None) or next(
            (l["text"] for l in under if "*" in l["text"]), None)

    # A mobile number is as long as some reference numbers. It must never be taken for one.
    references = [m.group() for l in lines if "@" not in l["text"] and all(l is not p for p, _ in phones)
                  for m in [re.search(r"(?<!\d)\d{10,16}(?!\d)", l["text"].replace(" ", ""))] if m]
    reference = references[0] if len(set(references)) == 1 else None

    def on_the_row_of(label: dict | None) -> dict | None:
        row = [l for l in lines if label and l is not label and abs(l["mid"] - label["mid"]) < 0.015 and _MONEY.search(l["text"])]
        return row[0] if len(row) == 1 else None

    total_label = next((l for l in lines if _TOTAL.search(l["text"])), None)
    total, fee = on_the_row_of(total_label), on_the_row_of(labels["fee"])
    money = [l for l in lines if l is not total and l is not fee and _MONEY.search(l["text"]) and parse_number(l["text"]) is not None
             and belongs_to(l) != "fee" and not _LABELS["fee"].search(l["text"])]
    amount = parse_number(max(money, key=lambda l: l["h"])["text"]) if money else None

    if total and fee and None not in (parse_number(total["text"]), parse_number(fee["text"])):
        # "More Details" scrolls the big amount off the screen; what is left still says it.
        sent = round(parse_number(total["text"]) - parse_number(fee["text"]), 2)
        if amount is None and sent > 0:
            amount = sent
        elif amount != sent:
            amount = None  # one of the three was misread
            notes.append("Amount, fee and total do not add up.")

    when = next((d for l in lines if (d := parse_date(l["text"]))), None)
    text = " ".join(l["text"] for l in lines)
    not_sent = any(_NOT_SENT.match(l["text"]) for l in lines)
    status = ("failed" if _FAILED.search(text) else "pending" if not_sent or _PENDING.search(text)
              else "success" if _SUCCESS.search(text) else None)
    if when:
        notes.append("Time read as Cairo time.")
    if status is None:
        notes.append("Transfer status not found.")
    found = [x for x in (amount, when, recipient, reference) if x is not None]
    return Extraction(amount_egp=amount, transfer_datetime=when.isoformat() if when else None, recipient=recipient,
                      transaction_reference=reference, transfer_status=status, readable=len(found) >= 2, notes=notes)


def ensure_binary() -> Path:
    if not BINARY.exists() or BINARY.stat().st_mtime < SOURCE.stat().st_mtime:
        BINARY.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["swiftc", "-O", str(SOURCE), "-o", str(BINARY)], check=True, capture_output=True, timeout=180)
    return BINARY


def read_images(paths: list[Path], timeout: float = 180) -> list[dict]:
    if sys.platform != "darwin":
        need_reader(Settings(analysis_mode="local"))
        return [_read_off_the_mac(path) for path in paths]
    done = subprocess.run([str(ensure_binary()), *map(str, paths)], capture_output=True, text=True, timeout=timeout, check=True)
    return [json.loads(line) for line in done.stdout.splitlines()]


def _read_off_the_mac(path: Path) -> dict:
    from .server_ocr import read_lines
    try:
        return {"lines": read_lines(path.read_bytes())}
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"error": type(exc).__name__}


class LocalOcrAnalyzer:
    mode = "local"

    def analyze(self, image_bytes: bytes, media_type: str, ctx: AnalysisContext) -> AnalysisResult:
        with tempfile.NamedTemporaryFile(suffix="." + media_type.split("/")[-1]) as f:
            f.write(image_bytes)
            f.flush()
            try:
                result = read_images([Path(f.name)])[0]
            except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
                return AnalysisResult(mode=self.mode, status="failed", error=f"On-device reader failed: {type(exc).__name__}")
        if "error" in result:
            return AnalysisResult(mode=self.mode, status="failed", error="On-device reader could not open the image.")
        return AnalysisResult(mode=self.mode, status="ok", extraction=extract_fields(result["lines"]))
