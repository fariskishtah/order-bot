import re
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.mark.parametrize("demo", [True, False])
def test_only_a_demo_shop_mentions_the_demo_to_staff(settings, demo):
    s = replace(settings, analysis_mode="local", shop=replace(settings.shop, demo=demo))
    with TestClient(create_app(s, start_telegram=False)) as c:
        login = c.get("/admin/login").text
        c.post("/admin/login", data={"password": "test-password", "csrf": re.search(r'name="csrf" value="([^"]+)"', login)[1]})
        page = c.get("/admin").text
    assert ("/admin/demo" in page) is demo
    assert ("ديمو" in page) is demo
