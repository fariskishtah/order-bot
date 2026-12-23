"""Money helpers. Amounts are always integer piastres (1 EGP = 100 piastres)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


def egp_to_piastres(value: object) -> int | None:
    """Convert an EGP amount (int, float, str like '1,250.50') to piastres. None if not parseable."""
    if value is None or isinstance(value, bool):
        return None
    try:
        text = str(value).strip().replace(",", "").replace("٬", "")
        text = text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789."))
        amount = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if amount.is_nan() or amount.is_infinite() or amount < 0:
        return None
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def left_after(total: int, paid: int) -> int:
    """What the courier collects. He takes whole pounds, so the piastres of what was paid count as a pound, for the customer."""
    return max(total - -(-paid // 100) * 100, 0)


def format_egp(piastres: int) -> str:
    """1250_00 -> '1,250 ج.م' ; 1250_50 -> '1,250.50 ج.م'"""
    pounds, rem = divmod(int(piastres), 100)
    text = f"{pounds:,}" if rem == 0 else f"{pounds:,}.{rem:02d}"
    return f"{text} ج.م"
