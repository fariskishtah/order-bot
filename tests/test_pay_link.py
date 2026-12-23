from dataclasses import replace

import pytest

from app import messages_ar as M
from app.bot import main_keyboard
from app.shop import ShopFileError, load_shop

LINK = "https://ipn.eg/C/Q/shop/instapay?ISIGN=made-up"
FILE = """name = "Shop"
name_ar = "محل"
business = "محل"
order_prefix = "SH"
[payment]
deposit_egp = 5
accounts = ["shop@instapay"]
holder_name = "Shop"
{extra}
[[products]]
sku = "A"
name = "a"
price_egp = 10
"""


def shop(tmp_path, extra):
    (tmp_path / "myshop").mkdir(exist_ok=True)
    (tmp_path / "myshop" / "shop.toml").write_text(FILE.format(extra=extra), encoding="utf-8")
    return load_shop("myshop", tmp_path)


def test_link_and_qr_are_read(tmp_path):
    (tmp_path / "myshop").mkdir()
    (tmp_path / "myshop" / "qr.png").write_bytes(b"x")
    s = shop(tmp_path, f'link = "{LINK}"\nqr = "qr.png"')
    assert s.pay_link == LINK and s.pay_qr.name == "qr.png"
    assert shop(tmp_path, "").pay_link == ""


@pytest.mark.parametrize("extra", ['link = "https://ipn.eg.evil.com/C/Q/shop/instapay"', 'link = "http://ipn.eg/C/Q/shop/instapay"',
                                   'link = "https://ipn.eg/C/Q/other/instapay"', 'qr = "missing.png"', 'qr = "../../secret.png"'])
def test_a_link_that_pays_someone_else_or_a_missing_picture_is_refused(tmp_path, extra):
    with pytest.raises(ShopFileError):
        shop(tmp_path, extra)


def test_the_pay_button_is_shown_only_while_payment_is_awaited():
    urls = lambda k: [b.url for row in k.inline_keyboard for b in row if b.url]  # noqa: E731
    assert urls(main_keyboard(1, LINK)) == [LINK] and urls(main_keyboard(1)) == []


def test_the_welcome_says_to_press_the_button(settings):
    s = replace(settings, shop=replace(settings.shop, pay_link=LINK))
    assert M.BUTTON_PAY in M.how_to_pay(s) and M.BUTTON_PAY not in M.how_to_pay(settings)
