from __future__ import annotations

import io
import itertools
import sys
from pathlib import Path

import pytest
from PIL import Image

from app.analysis.base import AnalysisResult, Extraction
from app.config import PROJECT_ROOT, Settings
from app.db import Database
from app.notifier import Notifier
from app.orders import bind_order, create_order


def private(path: Path) -> bool:
    """Only this user can open it. Windows has no such bits; there the user's own folder does that."""
    return sys.platform == "win32" or path.stat().st_mode & 0o077 == 0


class FakeSender:
    """Stands in for Telegram. Records messages; can be switched to fail."""

    def __init__(self):
        self.sent: list[tuple[int, str]] = []
        self.fail = False
        self._ids = itertools.count(1000)

    async def send(self, chat_id, text, reply_markup=None):
        if self.fail:
            raise ConnectionError("simulated Telegram outage")
        self.sent.append((chat_id, text))
        return next(self._ids)


class StubAnalyzer:
    """Returns a fixed extraction; mode 'simulation' so nothing external is called."""

    mode = "simulation"

    def __init__(self, extraction: Extraction | None = None, status: str = "ok", error: str | None = None):
        self.extraction = extraction
        self.status = status
        self.error = error
        self.calls = 0

    def analyze(self, image_bytes, media_type, ctx):
        self.calls += 1
        return AnalysisResult(mode=self.mode, status=self.status, extraction=self.extraction, error=self.error,
                              scenario="stub")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = Settings(data_dir=tmp_path / "data", fixtures_dir=PROJECT_ROOT / "fixtures" / "screenshots",
                 admin_password="test-password", session_secret="test-secret", telegram_enabled=False)
    s.ensure_dirs()
    return s


@pytest.fixture
def db(settings: Settings) -> Database:
    database = Database(settings.db_path)
    database.init_schema()
    return database


@pytest.fixture
def sender() -> FakeSender:
    return FakeSender()


@pytest.fixture
def notifier(db: Database, sender: FakeSender) -> Notifier:
    return Notifier(db, sender)


_color = itertools.count(1)


def make_png(seed: int | None = None) -> bytes:
    """A small, valid PNG whose bytes differ per call (so SHA-256 differs)."""
    n = seed if seed is not None else next(_color)
    img = Image.new("RGB", (64, 64), ((n * 37) % 256, (n * 91) % 256, (n * 53) % 256))
    img.putpixel((0, 0), (n % 256, (n // 256) % 256, 7))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def new_bound_order(db: Database, settings: Settings, user_id: int = 111, chat_id: int = 111):
    order = create_order(db, settings, "عميل تجريبي", "01012345678", "عنوان تجريبي للاختبار، القاهرة", {"SM-OUD-100": 1})
    result = bind_order(db, order["start_token"], user_id, chat_id, "tester")
    assert result.status == "bound"
    return result.order
