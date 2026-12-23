"""Moving a shop from the Mac to a server: what goes, what stays, and that nothing is left out."""

from __future__ import annotations

import io
import sqlite3
import tarfile

import pytest
from dotenv import dotenv_values

from app.config import PROJECT_ROOT
from tools import server

from .conftest import private

MAC = """# الأسرار
TELEGRAM_BOT_TOKEN=1:a$b
HOST=127.0.0.1
PORT=8000
ANALYSIS_MODE=local
LOCAL_AI_MODEL=gemma3:4b
BANK_SMS_FOLDER=/Users/x/y
BANK_SMS_SENDER="Banque Misr"
"""


def values(text):
    return dotenv_values(stream=io.StringIO(text), interpolate=False)


def test_server_settings_leave_out_what_exists_only_on_the_mac():
    got = values(server.server_env(MAC + "BANK_PHONE_KEY=" + "k" * 48 + "\n"))
    assert not {"HOST", "PORT", "BANK_SMS_FOLDER", "LOCAL_AI_MODEL"} & got.keys()
    assert got == {"TELEGRAM_BOT_TOKEN": "1:a$b", "ANALYSIS_MODE": "local", "BANK_SMS_SENDER": "Banque Misr",
                   "BANK_PHONE_KEY": "k" * 48, "N8N": "off"}


def test_the_phone_key_is_made_once_and_kept(tmp_path):
    env = tmp_path / ".env"
    env.write_text(MAC, encoding="utf-8")
    assert server.ensure_phone_key(env) is True
    text = env.read_text(encoding="utf-8")
    key = values(text)["BANK_PHONE_KEY"]
    assert len(key) >= 32 and private(env) and text.startswith(MAC)
    assert server.ensure_phone_key(env) is False
    assert values(env.read_text(encoding="utf-8"))["BANK_PHONE_KEY"] == key


@pytest.fixture
def project(tmp_path):
    for name in ("app/main.py", "app/__pycache__/x.pyc", "deploy/compose.yaml", "requirements.txt", "requirements-server.txt", ".dockerignore",
                 "fixtures/a.png", "dataset/labels.csv", "clients/one/shop.toml", "clients/one/instapay-qr.png", "clients/one/icon.svg",
                 "clients/one/.env", "clients/one/data/uploads/p.jpg", "clients/two/shop.toml", "data/real-receipts/1.jpg", ".env"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x")
    with sqlite3.connect(tmp_path / "clients/one/data/shop.sqlite3") as db:
        db.execute("CREATE TABLE t(a)")
        db.execute("INSERT INTO t VALUES (7)")
    return tmp_path


def names(raw):
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        return {m.name for m in tar if m.isfile()}


def test_the_code_goes_without_secrets_customers_or_other_shops(project):
    got = names(server.pack_code(project, "one"))
    assert {"app/main.py", "deploy/compose.yaml", "requirements-server.txt", ".dockerignore", "clients/one/shop.toml",
            "clients/one/instapay-qr.png", "clients/one/icon.svg"} <= got
    assert not [n for n in got if ".env" in n or "/data/" in n or n.startswith("data/") or "two" in n or "__pycache__" in n]


def test_the_data_goes_as_a_sound_copy_with_the_photos(project, tmp_path):
    raw = server.pack_data(project / "clients/one/data")
    assert names(raw) == {"shop.sqlite3", "uploads/p.jpg"}
    out = tmp_path / "out"
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        tar.extractall(out, filter="data")
    assert server.check_copy(out / "shop.sqlite3") is None
    with sqlite3.connect(out / "shop.sqlite3") as db:
        assert db.execute("SELECT a FROM t").fetchone() == (7,)


def test_a_damaged_copy_is_noticed(tmp_path):
    (tmp_path / "shop.sqlite3").write_bytes(b"not a database at all" * 100)
    assert server.check_copy(tmp_path / "shop.sqlite3")


@pytest.mark.parametrize("bad", ["../x", "One", "a b", "", "-x"])
def test_odd_shop_names_are_refused(bad):
    with pytest.raises(SystemExit):
        server.shop_name(bad)


def test_every_picture_a_shop_uses_is_in_the_server_image():
    """The QR once existed on the Mac only."""
    rules = (PROJECT_ROOT / ".dockerignore").read_text().split()
    pictures = {p.suffix for p in (PROJECT_ROOT / "clients").glob("*/*") if p.is_file() and p.name not in (".env", "shop.toml", ".DS_Store")}
    assert all(f"!clients/*/*{s}" in rules or f"!clients/*/icon{s}" in rules for s in pictures)
