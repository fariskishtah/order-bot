"""The panel is on the internet once the shop has a server, so its password cannot be guessed at full speed."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.security import LoginGuard


def test_guesses_are_stopped_and_allowed_again_later():
    guard = LoginGuard(limit=3, minutes=15)
    for second in range(3):
        assert not guard.closed(second)
        guard.wrong(second)
    assert guard.closed(3)
    assert guard.closed(14 * 60)
    assert not guard.closed(15 * 60 + 3)


@pytest.fixture
def login(settings):
    with TestClient(create_app(settings, start_telegram=False)) as client:
        def go(password):
            token = re.search(r'name="csrf" value="([^"]+)"', client.get("/admin/login").text).group(1)
            return client.post("/admin/login", data={"password": password, "csrf": token}, follow_redirects=False)
        yield go


def test_ten_wrong_passwords_close_the_login_even_for_the_right_one(login):
    assert [login("wrong").status_code for _ in range(10)] == [200] * 10
    assert login("test-password").status_code == 429


def test_a_right_password_forgets_earlier_mistakes(login):
    for _ in range(3):
        for _ in range(6):
            login("wrong")
        assert login("test-password").status_code == 303
