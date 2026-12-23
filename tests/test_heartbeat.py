"""An outside service hears from the app every minute and warns the owner when it stops. Nothing inside a dead app could."""
import httpx
import pytest

from app import main


@pytest.fixture
def calls(monkeypatch):
    seen = []

    class Client(httpx.AsyncClient):
        def __init__(self, **kw):
            super().__init__(transport=httpx.MockTransport(lambda r: seen.append(str(r.url)) or httpx.Response(200)), **kw)
    monkeypatch.setattr(main.httpx, "AsyncClient", Client)
    return seen


async def test_says_alive_only_while_the_bot_is_connected(settings, notifier, calls):
    settings.heartbeat_url = "https://alive.test/abc"
    await main.say_alive(settings, notifier)
    assert calls == ["https://alive.test/abc"]
    notifier.sender = main.UnavailableSender()
    await main.say_alive(settings, notifier)
    assert len(calls) == 1


async def test_silent_without_an_address(settings, notifier, calls):
    await main.say_alive(settings, notifier)
    assert calls == []


async def test_no_internet_is_not_an_error(settings, notifier, monkeypatch, caplog):
    class Broken(httpx.AsyncClient):
        async def get(self, *a, **k):
            raise httpx.ConnectError("secret-address")
    monkeypatch.setattr(main.httpx, "AsyncClient", Broken)
    settings.heartbeat_url = "https://alive.test/secret-address"
    await main.say_alive(settings, notifier)
    assert "secret-address" not in caplog.text


@pytest.mark.parametrize("n8n_used, key, silent_for, app_does_it", [
    (True, "k", 10, False), (True, "k", 400, True), (True, "", 400, False),
    (False, "", 0, True), (False, "k", 0, True)])  # a server without n8n: always the app
def test_who_runs_the_reminders(settings, n8n_used, key, silent_for, app_does_it):
    from app.main import app_runs_automation
    settings.n8n_used, settings.automation_api_key = n8n_used, key
    assert app_runs_automation(settings, silent_for) is app_does_it


@pytest.mark.parametrize("n8n_used, alerts", [(True, 1), (False, 0)])
async def test_staff_hear_about_a_silent_n8n_only_where_there_is_one(db, settings, notifier, sender, n8n_used, alerts):
    from app import messages_ar as M
    from app.automation import run_everything
    settings.n8n_used, settings.staff_chat_id = n8n_used, 999
    await run_everything(db, settings, notifier)
    assert db.one("SELECT COUNT(*) AS n FROM notifications WHERE dedupe_key LIKE 'n8n_silent:%'")["n"] == alerts
