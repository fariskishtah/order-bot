"""Comparing the payer's name in the bank's message with other names. A name only helps to choose; it never proves payment."""

from __future__ import annotations

import re

from .analysis.local_ocr import clean

_LETTERS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي", "ـ": ""})


def words(name: str) -> list[str]:
    """Empty for a name that the bank hides (MONA D****): many people share what is left of it."""
    if "*" in (name or ""):
        return []
    text = re.sub(r"[\u064b-\u0652]", "", clean(name or "")).translate(_LETTERS).casefold()
    text = re.sub(r"\b(عبد|ابو|abdel|abd el|abu)\s+", r"\1", text)
    return re.findall(r"[^\W\d_]{2,}", text)


def same_person(a: str, b: str) -> bool:
    """The bank writes one payer the same way every time, so anything but an equal name is someone else."""
    return len(words(a)) > 1 and words(a) == words(b)


def matches_customer(payer: str, customer: str) -> bool:
    """People type a short form of their name: the first name and one more must be the payer's."""
    p, c = words(payer), words(customer)
    return len(p) > 1 and len(c) > 1 and p[0] == c[0] and len(set(p[1:]) & set(c[1:])) > 0


def is_customer(payer: str, customer: str) -> bool:
    """Sure enough to confirm without a picture: three names or more, all of them the payer's and in the same order.
    Two equal names are not enough where so many people are called Mohamed Ahmed."""
    p, c = words(payer), words(customer)
    rest = iter(p[1:])
    return len(c) >= 3 and p[:1] == c[:1] and all(word in rest for word in c[1:])
