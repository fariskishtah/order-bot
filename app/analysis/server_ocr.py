"""LOCAL AI MODE on a Linux server: the free reader when there is no Mac.

Two free programs inside the container read each line, and no image leaves the server. RapidOCR finds the lines and
reads digits and English; Tesseract is asked about the lines it is unsure of, which are the Arabic ones (twice: once for
the words, once for the digits). The fields are
then found by the same code as on the Mac. When the two disagree about an amount, the amount is left out.
"""

from __future__ import annotations

import io
import os
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor

from .base import AnalysisContext, AnalysisResult
from .local_ocr import clean, extract_fields, parse_number

SURE = .9
_ARABIC = re.compile(r"[\u0621-\u064a]")
_CURRENCY = re.compile(r"egp|جنيه|\d\s*ج|ج\.?\s?م", re.I)
_BARE_AMOUNT = re.compile(r"^\W*\d[\d,]*[.,]\d{2}\W*$")  # the currency word beside it was not read
_NUMBER = re.compile(r"\d[\d.,:]*\d|\d")
UNREAD = "<an amount that could not be read>"
_CURRENCY_ONLY = re.compile(r"^\W*(ج\.?\s?م+\.?|جنيه|egp)\W*$", re.I)
_lock = threading.Lock()
_engine = None


def needs_arabic(latin: str, score: float) -> bool:
    return score < SURE or bool(_BARE_AMOUNT.match(latin))


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def with_digits(words: str, digits: str) -> str:
    """One Arabic line from two readings of it: the Arabic one loses first digits (12 becomes 2), the English one loses words.
    A number is kept only when the end that both saw is the same."""
    words, digits = clean(words), clean(digits)
    if not re.search(r"\d", words) or not _ARABIC.search(words):
        return words
    numbers = _NUMBER.findall(digits)
    if _CURRENCY.search(words):
        fits = len(numbers) == 1 and _digits(numbers[0]).endswith(_digits(words))
        return f"{numbers[0]} جنيه" if fits else UNREAD if numbers or _digits(words) else words
    used = []
    for number in _NUMBER.findall(words):
        same_kind = [n for n in numbers if n not in used and (":" in n) == (":" in number) and _digits(n).endswith(_digits(number))
                     and (len(_digits(n)) == 4) == (len(_digits(number)) == 4)]
        if len(same_kind) != 1:
            return ""
        used.append(same_kind[0])
    replacements = iter(used)
    return _NUMBER.sub(lambda _: next(replacements), words)


def best_text(latin: str, score: float, arabic: str | None) -> str:
    """One line of text from both programs. `arabic` is None when the second one was not asked."""
    if arabic is None:
        return latin
    if arabic == UNREAD:
        return UNREAD
    arabic = clean(arabic)
    number = re.search(r"\d[\d,]*[.,]\d{2}(?!\d)", latin)
    if number and len(latin) - len(number.group()) <= 6 and ":" not in latin:
        same = parse_number(arabic) in (None, parse_number(number.group()))
        return f"{number.group()} جنيه" if same else UNREAD
    if score < SURE and _ARABIC.search(arabic):
        return arabic
    return latin if score >= .5 else ""


def join_currency(lines: list[dict]) -> list[dict]:
    """On some screens the amount and the currency word are found as two pieces of one row.
    When the largest amount on the screen could not be read, no smaller one (the fee) may take its place."""
    words = [l for l in lines if _CURRENCY_ONLY.match(l["text"])]
    unread = max((l["h"] for l in lines if l["text"] == UNREAD), default=0)
    out = []
    for l in lines:
        if any(l is w for w in words) or l["text"] == UNREAD or (l["h"] < unread and _CURRENCY.search(l["text"])):
            continue
        beside = any(abs(l["y"] + l["h"] / 2 - w["y"] - w["h"] / 2) < .015 for w in words)
        out.append({**l, "text": l["text"].strip(" .") + " جنيه"} if beside and _BARE_AMOUNT.match(l["text"]) else l)
    return out


def _rapid():
    global _engine
    if _engine is None:
        os.environ["ORT_DISABLE_TELEMETRY"] = "1"  # its engine would report usage statistics to Microsoft
        import onnxruntime
        onnxruntime.disable_telemetry_events()
        from rapidocr import RapidOCR
        _engine = RapidOCR(params={"Global.use_cls": False, "Global.text_score": 0.0, "Global.log_level": "critical",
                                   "EngineConfig.onnxruntime.intra_op_num_threads": 2})
    return _engine


def _read_arabic(line) -> str:
    from PIL import ImageOps, ImageStat
    line = ImageOps.autocontrast(line.convert("L"))
    if ImageStat.Stat(line).mean[0] < 128:
        line = ImageOps.invert(line)  # dark screens
    line = ImageOps.expand(line.resize((max(1, line.width * 48 // line.height), 48)), 10, fill=255)
    png = io.BytesIO()
    line.save(png, "PNG")

    def read(language: str) -> str:
        done = subprocess.run(["tesseract", "stdin", "stdout", "-l", language, "--psm", "7"], input=png.getvalue(),
                              capture_output=True, timeout=20, check=True, env={**os.environ, "OMP_THREAD_LIMIT": "1"})
        return done.stdout.decode("utf-8", "replace").strip()

    words = read("ara+eng")
    return with_digits(words, read("eng")) if re.search(r"\d", clean(words)) else words


def read_lines(image_bytes: bytes) -> list[dict]:
    """The same shape as tools/ocr.swift: text, and its place as fractions of the image."""
    import numpy as np
    from PIL import Image, ImageOps
    image = ImageOps.exif_transpose(Image.open(io.BytesIO(image_bytes))).convert("RGB")
    image.thumbnail((2000, 2000))
    with _lock:  # one picture at a time, so that a busy hour cannot fill the memory
        pixels = np.asarray(image)[:, :, ::-1]
        found = _rapid()(pixels, use_det=True, use_cls=False, use_rec=True)
        places = _rapid()(pixels, use_det=True, use_cls=False, use_rec=False).boxes  # also the lines it could not read at all
        read = list(zip(found.boxes if found.boxes is not None else [], found.txts or [], found.scores or []))
        read += [(p, "", 0.0) for p in (places if places is not None else []) if not any(np.allclose(p, b) for b, _, _ in read)]

        def line(piece) -> dict | None:
            box, latin, score = piece
            (left, top), (right, bottom) = ([float(v) for v in edge] for edge in (box.min(axis=0), box.max(axis=0)))
            height = bottom - top
            if height < 4 or right - left < 4:
                return None
            around = (max(0, left - height * .35), max(0, top - height * .2),
                      min(image.width, right + height * .35), min(image.height, bottom + height * .2))
            arabic = _read_arabic(image.crop(tuple(int(v) for v in around))) if needs_arabic(latin, score) else None
            return {"text": best_text(latin, float(score), arabic), "x": left / image.width, "y": top / image.height,
                    "w": (right - left) / image.width, "h": height / image.height}

        with ThreadPoolExecutor(2) as two:
            lines = [l for l in two.map(line, read) if l and l["text"]]
    return join_currency(lines)


class ServerOcrAnalyzer:
    mode = "local"

    def analyze(self, image_bytes: bytes, media_type: str, ctx: AnalysisContext) -> AnalysisResult:
        try:
            return AnalysisResult(mode=self.mode, status="ok", extraction=extract_fields(read_lines(image_bytes)))
        except Exception as exc:  # any fault in a reader means "not read": the bank's message still decides
            return AnalysisResult(mode=self.mode, status="failed", error=f"On-server reader failed: {type(exc).__name__}")
