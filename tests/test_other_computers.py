"""The project on a computer that is not the owner's Mac: Windows, Ubuntu, and n8n on a server."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys

import pytest
from dotenv import dotenv_values

from app.analysis import local_ocr
from app.config import PROJECT_ROOT
from tools import first_setup, server

BUILD = [sys.executable, str(PROJECT_ROOT / "n8n" / "build.py"), "--client", "luna-boutique"]


def test_the_picture_tools_use_the_other_reader_off_the_mac(monkeypatch, tmp_path):
    good, broken = tmp_path / "a.png", tmp_path / "b.png"
    good.write_bytes(b"good")
    broken.write_bytes(b"broken")

    def read(image):
        if image == b"broken":
            raise ValueError
        return [{"text": "100 EGP"}]
    monkeypatch.setattr("sys.platform", "win32")
    monkeypatch.setattr("app.analysis.server_ocr.read_lines", read)
    monkeypatch.setattr("app.config.has_server_reader", lambda: False)
    with pytest.raises(SystemExit, match="--reader"):
        local_ocr.read_images([good])
    monkeypatch.setattr("app.config.has_server_reader", lambda: True)
    assert local_ocr.read_images([good, broken]) == [{"lines": [{"text": "100 EGP"}]}, {"error": "ValueError"}]


def test_the_workflows_can_call_the_app_at_another_address(tmp_path):
    # An old Windows code page: the files hold Arabic and must still be written.
    subprocess.run([*BUILD, "--app-url", "http://127.0.0.1:8123/", "--out", str(tmp_path)], check=True, cwd=PROJECT_ROOT,
                   env={**os.environ, "PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252", "LC_ALL": "C", "PYTHONCOERCECLOCALE": "0"})
    files = list(tmp_path.glob("*.json"))
    flows = [json.loads(f.read_text(encoding="utf-8")) for f in files]
    urls = {n["parameters"]["url"] for flow in flows for n in flow["nodes"] if "url" in n["parameters"]}
    assert len(files) == 5 and all(u.startswith("http://127.0.0.1:8123/api/automation/") for u in urls)
    assert "عميل تجريبي" in "".join(f.read_text(encoding="utf-8") for f in files)


def test_the_files_in_the_project_are_what_the_builder_makes(tmp_path):
    subprocess.run([sys.executable, str(PROJECT_ROOT / "n8n" / "build.py"), "--app-url", "http://host.docker.internal:8000",
                    "--out", str(tmp_path)], check=True, cwd=PROJECT_ROOT)
    kept = {f.name: f.read_text(encoding="utf-8") for f in (PROJECT_ROOT / "n8n").glob("*.json")}
    assert kept == {f.name: f.read_text(encoding="utf-8") for f in tmp_path.glob("*.json")}


@pytest.mark.parametrize("line, n8n", [("", "off"), ("SERVER_N8N=on\n", "on"), ("SERVER_N8N=off\n", "off")])
def test_a_server_uses_n8n_only_when_asked(line, n8n):
    text = server.server_env("AUTOMATION_API_KEY=k\nN8N=on\n" + line)
    assert dotenv_values(stream=io.StringIO(text)) == {"AUTOMATION_API_KEY": "k", "N8N": n8n}


def test_the_first_settings_have_their_own_secrets_and_are_never_replaced(tmp_path):
    (tmp_path / ".env.example").write_text((PROJECT_ROOT / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")
    assert first_setup.make_env(tmp_path) is True
    env = dotenv_values(tmp_path / ".env", interpolate=False)
    made = [env[k] for k in ("ADMIN_PASSWORD", "SESSION_SECRET", "AUTOMATION_API_KEY", "N8N_WEBHOOK_KEY")]
    assert len(set(made)) == 4 and all(len(v) >= 12 for v in made) and len(env["SESSION_SECRET"]) >= 32
    assert env["ANALYSIS_MODE"] == "simulation" and env["TELEGRAM_BOT_TOKEN"] == ""
    before = (tmp_path / ".env").read_bytes()
    assert first_setup.make_env(tmp_path) is False
    assert (tmp_path / ".env").read_bytes() == before


def test_a_first_move_without_the_banks_name_stops_before_the_server(monkeypatch, tmp_path):
    """The server's shop would refuse to start: the phone key needs the bank's sender name."""
    home = tmp_path / "clients" / "one"
    home.mkdir(parents=True)
    (home / ".env").write_text("PORT=1\nBANK_SMS_SENDER=\n", encoding="utf-8")
    monkeypatch.setattr(server, "ROOT", tmp_path)
    monkeypatch.setattr(server, "running_here", lambda _: False)

    class NoServer:
        def run(self, *_a, **_k):
            raise AssertionError("the server was touched")
    with pytest.raises(SystemExit, match="BANK_SMS_SENDER"):
        server.send(NoServer(), "one", "shop.example.com", first=True)
    assert "BANK_PHONE_KEY" not in (home / ".env").read_text(encoding="utf-8")
