"""The shop started by the Mac itself: it comes back after a crash, a restart, or a start without internet."""

from __future__ import annotations

import logging
import plistlib

import pytest

from app import mac_service as V
from app.__main__ import wait_for_telegram


def test_the_job_starts_the_shop_and_brings_it_back(tmp_path):
    job = plistlib.loads(V.job("payment-test", tmp_path))
    assert job["Label"] == "com.orderbot.payment-test"
    assert job["ProgramArguments"] == [str(tmp_path / ".venv/bin/python"), "-m", "app", "--client", "payment-test", "--service"]
    assert (job["WorkingDirectory"], job["RunAtLoad"], job["KeepAlive"]) == (str(tmp_path), True, True)
    assert "EnvironmentVariables" not in job  # secrets stay in .env


@pytest.mark.parametrize("name", ["../x", "A b", ""])
def test_odd_names_are_refused(name):
    with pytest.raises(SystemExit):
        V.shop_name(name)


def test_it_is_not_switched_on_while_another_copy_runs(monkeypatch, tmp_path):
    done = []
    monkeypatch.setattr(V, "answers", lambda client: True)
    monkeypatch.setattr(V, "launchctl", lambda *a: done.append(a))
    with pytest.raises(SystemExit, match="شغال"):
        V.switch_on("payment-test", tmp_path)
    assert not done and not list(tmp_path.iterdir())


def test_it_waits_for_the_internet_before_starting():
    tries = iter([False, False, True])
    waits = []
    wait_for_telegram(lambda: next(tries), waits.append)
    assert len(waits) == 2


@pytest.mark.parametrize("service, status, stops", [(True, "error", True), (True, "connected", False), (False, "error", False)])
def test_a_shop_whose_bot_did_not_start_stops_to_be_started_again(service, status, stops):
    from app.main import must_restart
    assert must_restart(service, status) is stops


def test_the_log_file_hides_the_token_and_does_not_grow_for_ever(settings, tmp_path):
    from logging.handlers import RotatingFileHandler

    from app.main import configure_logging
    settings.telegram_bot_token = "123456:secret-token-value"
    root = logging.getLogger()
    before, level = root.handlers[:], root.level
    try:
        configure_logging(settings, tmp_path / "shop.log")
        logging.getLogger("x").warning("calling /bot123456:secret-token-value/getMe")
        added = [h for h in root.handlers if h not in before]
        assert [type(h) for h in added] == [RotatingFileHandler] and added[0].maxBytes and added[0].backupCount
        text = (tmp_path / "shop.log").read_text()
        assert "getMe" in text and "secret-token-value" not in text
    finally:
        for h in root.handlers[:]:
            if h not in before:
                root.removeHandler(h)
                h.close()
        root.setLevel(level)
