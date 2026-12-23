"""Everything that differs from one shop to the next, read from clients/<name>/shop.toml.

The code holds no shop names, products, prices, accounts or policies.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .money import egp_to_piastres
from .phone import normalize_phone

CLIENTS_DIR = Path(__file__).resolve().parent.parent / "clients"
DEFAULT_CLIENT = "scent-maison"
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,30}$")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


class ShopFileError(ValueError):
    pass


@dataclass(frozen=True)
class Product:
    sku: str
    name_ar: str
    name_en: str
    size: str
    price_piastres: int
    notes_ar: str = ""
    palette: tuple[str, str] = ("#5d574e", "#c9bfae")
    in_stock: bool = True


@dataclass(frozen=True)
class Faq:
    question: str
    answer: str
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class Shop:
    slug: str
    name: str
    name_ar: str
    business: str
    order_prefix: str
    demo: bool
    deposit_piastres: int
    accounts: tuple[str, ...]        # InstaPay addresses and/or mobile numbers; the first is shown to customers
    holder_name: str
    products: tuple[Product, ...]
    tagline: str = ""
    max_qty: int = 5
    support_phone: str = ""
    support_hours: str = ""
    faq: tuple[Faq, ...] = ()
    tone: str = ""
    picture: str = "card"            # "bottle" or "card" on the shop page
    accent: str = ""
    pay_link: str = ""               # the shop's own InstaPay link; opens the app on the shop's account
    pay_qr: Path | None = None       # the picture InstaPay gives with it
    by_sku: dict[str, Product] = field(init=False, compare=False, repr=False)

    def __post_init__(self):
        object.__setattr__(self, "by_sku", {p.sku: p for p in self.products})

    @property
    def monogram(self) -> str:
        return self.order_prefix


def load_shop(slug: str = DEFAULT_CLIENT, clients_dir: Path = CLIENTS_DIR) -> Shop:
    """Reads and checks a shop file. Every problem is reported at once, in plain words."""
    if not _SLUG.match(slug):
        raise ShopFileError(f"'{slug}' is not a valid client name. Use small English letters, numbers and dashes.")
    path = clients_dir / slug / "shop.toml"
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ShopFileError(f"{path} does not exist.") from None
    except tomllib.TOMLDecodeError as exc:
        raise ShopFileError(f"{path}: {exc}") from None

    problems: list[str] = []

    def text(table: dict, key: str, where: str = "", required: bool = True) -> str:
        value = str(table.get(key, "")).strip()
        if required and not value:
            problems.append(f"{where}{key} is missing")
        return value

    def money(table: dict, key: str, where: str) -> int:
        value = egp_to_piastres(table.get(key))
        if not value:
            problems.append(f"{where}{key} must be a price above 0")
        return value or 0

    payment, support, agent, look = (raw.get(k, {}) for k in ("payment", "support", "assistant", "look"))
    accounts = tuple(str(a).strip() for a in payment.get("accounts", []) if str(a).strip())
    if not accounts:
        problems.append("payment.accounts needs an InstaPay address or a mobile number")
    for a in accounts:
        if "@" not in a and not re.fullmatch(r"01[0125]\d{8}", normalize_phone(a)):
            problems.append(f"payment.accounts: '{a}' is neither an InstaPay address nor an Egyptian mobile number")
    pay_link = text(payment, "link", required=False)
    if pay_link:
        url = urlsplit(pay_link)
        owner = re.fullmatch(r"/C/Q/([^/]+)/instapay/?", url.path)
        if url.scheme != "https" or url.netloc != "ipn.eg" or not owner:
            problems.append("payment.link must be the link inside the shop's InstaPay QR (https://ipn.eg/C/Q/...)")
        elif f"{owner.group(1)}@instapay".lower() not in {a.lower() for a in accounts}:
            problems.append(f"payment.link pays {owner.group(1)}@instapay, which is not in payment.accounts")
    pay_qr = None
    if qr := text(payment, "qr", required=False):
        pay_qr = path.parent / Path(qr).name
        if Path(qr).name != qr or not pay_qr.is_file():
            problems.append(f"payment.qr: there is no picture {qr} in {path.parent}")
    products = []
    for n, p in enumerate(raw.get("products", []), 1):
        where = f"product {n}: "
        colors = tuple(p.get("colors", ("#5d574e", "#c9bfae")))
        if len(colors) != 2 or not all(_COLOR.match(str(c)) for c in colors):
            problems.append(f"{where}colors must be two values like \"#a86a74\"")
        products.append(Product(sku=text(p, "sku", where), name_ar=text(p, "name", where),
                                name_en=text(p, "name_en", where, False), size=text(p, "size", where, False),
                                price_piastres=money(p, "price_egp", where), notes_ar=text(p, "description", where, False),
                                palette=colors, in_stock=bool(p.get("in_stock", True))))
    if not products:
        problems.append("add at least one [[products]]")
    skus = [p.sku for p in products]
    if len(set(skus)) != len(skus):
        problems.append("two products have the same sku")
    prefix = text(raw, "order_prefix")
    if prefix and not re.fullmatch(r"[A-Z]{2,4}", prefix):
        problems.append("order_prefix must be 2 to 4 capital English letters")
    accent = text(look, "accent", "look.", False)
    if accent and not _COLOR.match(accent):
        problems.append("look.accent must be a value like \"#a8844d\"")
    shop = dict(
        slug=slug, name=text(raw, "name"), name_ar=text(raw, "name_ar"), business=text(raw, "business"),
        tagline=text(raw, "tagline", required=False), order_prefix=prefix, demo=bool(raw.get("demo", False)),
        max_qty=int(raw.get("max_quantity", 5)), deposit_piastres=money(payment, "deposit_egp", "payment."),
        accounts=accounts, holder_name=text(payment, "holder_name", "payment."), products=tuple(products),
        support_phone=text(support, "phone", required=False), support_hours=text(support, "hours", required=False),
        faq=tuple(Faq(text(f, "question", "faq: "), text(f, "answer", "faq: "), tuple(f.get("keywords", ())))
                  for f in raw.get("faq", [])),
        tone=text(agent, "tone", required=False), picture=look.get("picture", "card"), accent=accent,
        pay_link=pay_link, pay_qr=pay_qr)
    if problems:
        raise ShopFileError(f"{path}:\n  - " + "\n  - ".join(problems))
    return Shop(**shop)
