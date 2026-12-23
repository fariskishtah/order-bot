"""Egyptian mobile numbers in one form: 01xxxxxxxxx."""

import re


def normalize_phone(raw: str) -> str:
    digits = raw.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    digits = re.sub(r"[\s\-()]", "", digits)
    if digits.startswith("+20"):
        digits = "0" + digits[3:]
    elif digits.startswith("0020"):
        digits = "0" + digits[4:]
    return digits
