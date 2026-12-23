"""Deterministic checks on extracted screenshot fields.

These checks compare what a screenshot *says*. Passing them never proves money
arrived: staff must verify the receiving account before confirming an order.
Missing values are treated as uncertainty, never as fraud.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .analysis.base import Extraction
from .money import egp_to_piastres, format_egp
from .phone import normalize_phone

PASS, FAIL, UNCERTAIN = "pass", "fail", "uncertain"

ALL_PASS_SUMMARY = "Screenshot details match — payment receipt still requires staff verification."
ALL_PASS_SUMMARY_AR = "بيانات الصورة مطابقة — لكن لازم موظف يتأكد إن التحويل وصل فعلًا في الحساب."

# Overall results
MATCH = "match"              # every check passed -> still NEEDS_REVIEW
MISMATCH = "mismatch"        # clear mismatch (amount / recipient / old date) -> ask for another proof
UNREADABLE = "unreadable"    # screenshot unreadable -> ask for a clearer one
FLAGGED = "flagged"          # reused reference or image -> human review, no accusation to the customer
INCOMPLETE = "incomplete"      # fine so far, but the screen hides the reference or date -> ask once for the full receipt
UNCERTAIN_RESULT = "uncertain"  # some values missing/ambiguous -> human review
ANALYSIS_FAILED = "analysis_failed"  # analysis provider failed -> human review

CLEAR_MISMATCH_KEYS = ("status", "amount", "recipient", "date")


@dataclass
class CheckResult:
    key: str
    outcome: str
    explanation: str
    customer_detail: dict = field(default_factory=dict)


@dataclass
class RuleContext:
    order_id: int
    order_created_at: datetime
    deposit_piastres: int
    expected_recipients: tuple[str, ...]
    clock_tolerance: timedelta
    image_sha256: str
    now: datetime


_ZERO_WIDTH = re.compile(r"[​-‏‪-‮⁦-⁩﻿]")


def normalize_recipient(value: str) -> str:
    """Conservative: Unicode NFKC, drop invisible marks, casefold, collapse whitespace."""
    text = unicodedata.normalize("NFKC", value)
    text = _ZERO_WIDTH.sub("", text).casefold()
    return re.sub(r"\s+", " ", text).strip()


def normalize_reference(value: str | None) -> str | None:
    if not value:
        return None
    text = unicodedata.normalize("NFKC", value)
    text = re.sub(r"[\s\-_]", "", _ZERO_WIDTH.sub("", text)).upper()
    return text or None


def parse_transfer_datetime(value: str | None) -> tuple[datetime | None, str | None]:
    """Return (aware datetime, problem). Naive or unparseable values are ambiguous."""
    if not value:
        return None, "missing"
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None, "unparseable"
    if parsed.tzinfo is None:
        return None, "no_timezone"
    return parsed, None


def check_readable(ex: Extraction) -> CheckResult:
    if ex.readable:
        return CheckResult("readable", PASS, "الصورة مقروءة.")
    return CheckResult("readable", FAIL, "الصورة غير مقروءة أو مش صورة تحويل واضحة.")


def check_required_fields(ex: Extraction) -> CheckResult:
    names = {
        "amount_egp": "المبلغ",
        "transfer_datetime": "التاريخ",
        "recipient": "المستلم",
        "transaction_reference": "رقم العملية",
    }
    missing = [label for attr, label in names.items() if getattr(ex, attr) in (None, "")]
    if not missing:
        return CheckResult("required_fields", PASS, "كل الحقول المطلوبة ظاهرة.")
    return CheckResult("required_fields", UNCERTAIN, "حقول ناقصة أو مش واضحة: " + "، ".join(missing) + ".")


def check_status(ex: Extraction) -> list[CheckResult]:
    """Only when the analyzer read a state, so older results keep their meaning."""
    if ex.transfer_status is None:
        return []
    if ex.transfer_status == "success":
        return [CheckResult("status", PASS, "الصورة بتقول إن التحويل تم بنجاح.")]
    return [CheckResult("status", FAIL, "الصورة بتقول إن التحويل لسه ما تمش أو فشل.")]


def check_amount(ex: Extraction, ctx: RuleContext) -> CheckResult:
    amount = egp_to_piastres(ex.amount_egp)
    required = format_egp(ctx.deposit_piastres)
    if amount is None:
        return CheckResult("amount", UNCERTAIN, f"المبلغ مش واضح. المطلوب {required} على الأقل.")
    detail = {"found": format_egp(amount), "required": required}
    if amount >= ctx.deposit_piastres:
        return CheckResult("amount", PASS, f"المبلغ {format_egp(amount)} ≥ العربون المطلوب {required}.", detail)
    return CheckResult("amount", FAIL, f"المبلغ {format_egp(amount)} أقل من العربون المطلوب {required}.", detail)


def _account(value: str) -> tuple[str, str]:
    text = normalize_recipient(value)
    phone = normalize_phone(text)
    if re.fullmatch(r"01[0125]\d{8}", phone):
        return phone, "phone"
    return text, "address" if "@" in text else "name"


def check_recipient(ex: Extraction, ctx: RuleContext) -> CheckResult:
    expected_display = ctx.expected_recipients[0] if ctx.expected_recipients else ""
    detail = {"expected": expected_display}
    if not ex.recipient:
        return CheckResult("recipient", UNCERTAIN, "اسم أو عنوان المستلم مش ظاهر.", detail)
    found, kind = _account(ex.recipient)
    accounts = [_account(r) for r in ctx.expected_recipients]
    if found in {value for value, _ in accounts}:
        return CheckResult("recipient", PASS, f"المستلم «{ex.recipient}» مطابق للحساب المتوقع.", detail)
    if "*" in found or "•" in found:
        return CheckResult("recipient", UNCERTAIN, f"المستلم «{ex.recipient}» ظاهر بشكل مخفي جزئيًا؛ محتاج مراجعة.", detail)
    if kind not in {k for _, k in accounts} or kind == "name":  # e.g. a mobile number, when only the address is set up
        return CheckResult("recipient", UNCERTAIN, f"المستلم «{ex.recipient}» مش من نفس نوع الحساب المسجل عندنا؛ محتاج مراجعة.", detail)
    return CheckResult("recipient", FAIL, f"المستلم «{ex.recipient}» مختلف عن الحساب المتوقع «{expected_display}».", detail)


def check_date(ex: Extraction, ctx: RuleContext) -> CheckResult:
    parsed, problem = parse_transfer_datetime(ex.transfer_datetime)
    if problem == "missing":
        return CheckResult("date", UNCERTAIN, "تاريخ التحويل مش ظاهر.")
    if problem == "no_timezone":
        return CheckResult("date", UNCERTAIN, f"التاريخ «{ex.transfer_datetime}» من غير منطقة زمنية؛ محتاج مراجعة يدوية.")
    if problem:
        return CheckResult("date", UNCERTAIN, f"مش قادرين نقرا التاريخ «{ex.transfer_datetime}»؛ محتاج مراجعة يدوية.")
    earliest = ctx.order_created_at - ctx.clock_tolerance
    latest = ctx.now + ctx.clock_tolerance
    if parsed < earliest:
        return CheckResult("date", FAIL, "تاريخ التحويل أقدم من وقت إنشاء الطلب (مع هامش السماح).")
    if parsed > latest:
        return CheckResult("date", UNCERTAIN, "تاريخ التحويل في المستقبل؛ ممكن فرق ساعة في الجهاز. محتاج مراجعة.")
    return CheckResult("date", PASS, "تاريخ التحويل بعد إنشاء الطلب ومنطقي.")


def check_reference_unique(conn: sqlite3.Connection, ex: Extraction, ctx: RuleContext) -> CheckResult:
    ref = normalize_reference(ex.transaction_reference)
    if ref is None:
        return CheckResult("reference_unique", UNCERTAIN, "رقم العملية مش ظاهر، فمش قادرين نتأكد إنه مش متكرر.")
    rows = conn.execute(
        "SELECT DISTINCT o.order_number FROM payment_proofs p JOIN orders o ON o.id = p.order_id "
        "WHERE p.txn_ref_normalized = ? AND p.order_id != ?",
        (ref, ctx.order_id),
    ).fetchall()
    if rows:
        others = "، ".join(r["order_number"] for r in rows)
        return CheckResult("reference_unique", FAIL, f"رقم العملية «{ex.transaction_reference}» مستخدم قبل كده في طلب تاني: {others}.")
    return CheckResult("reference_unique", PASS, f"رقم العملية «{ex.transaction_reference}» مش مستخدم في أي طلب تاني.")


def check_image_unique(conn: sqlite3.Connection, ctx: RuleContext) -> CheckResult:
    rows = conn.execute(
        "SELECT DISTINCT o.order_number FROM payment_proofs p JOIN orders o ON o.id = p.order_id "
        "WHERE p.sha256 = ? AND p.order_id != ?",
        (ctx.image_sha256, ctx.order_id),
    ).fetchall()
    if rows:
        others = "، ".join(r["order_number"] for r in rows)
        return CheckResult("image_unique", FAIL, f"نفس الصورة بالظبط اتبعتت قبل كده لطلب تاني: {others}.")
    return CheckResult("image_unique", PASS, "الصورة مش متكررة مع أي طلب تاني (SHA-256).")


def run_checks(conn: sqlite3.Connection, ex: Extraction, ctx: RuleContext) -> list[CheckResult]:
    return [
        check_readable(ex),
        check_required_fields(ex),
        *check_status(ex),
        check_amount(ex, ctx),
        check_recipient(ex, ctx),
        check_date(ex, ctx),
        check_reference_unique(conn, ex, ctx),
        check_image_unique(conn, ctx),
    ]


def image_only_checks(conn: sqlite3.Connection, ctx: RuleContext) -> list[CheckResult]:
    """Used when analysis failed: the hash check still works without extraction."""
    return [check_image_unique(conn, ctx)]


def overall_result(checks: list[CheckResult]) -> str:
    by_key = {c.key: c for c in checks}
    # Reuse of a reference or image goes to a human first; we never accuse the customer.
    if any(by_key.get(k) and by_key[k].outcome == FAIL for k in ("reference_unique", "image_unique")):
        return FLAGGED
    if by_key.get("readable") and by_key["readable"].outcome == FAIL:
        return UNREADABLE
    if any(by_key.get(k) and by_key[k].outcome == FAIL for k in CLEAR_MISMATCH_KEYS):
        return MISMATCH
    unsure = {c.key for c in checks if c.outcome != PASS}
    if by_key.get("status") and "required_fields" in unsure and unsure <= {"required_fields", "date", "reference_unique"}:
        return INCOMPLETE
    if any(c.outcome != PASS for c in checks):
        return UNCERTAIN_RESULT
    return MATCH


RESULT_LABELS_AR = {
    MATCH: "البيانات مطابقة (لسه محتاج تأكيد الموظف)",
    MISMATCH: "عدم تطابق واضح",
    UNREADABLE: "الصورة غير مقروءة",
    FLAGGED: "تكرار مشبوه — مراجعة يدوية",
    INCOMPLETE: "التحويل شكله سليم بس رقم العملية أو التاريخ مش ظاهر",
    UNCERTAIN_RESULT: "بيانات ناقصة أو غير مؤكدة — مراجعة يدوية",
    ANALYSIS_FAILED: "فشل التحليل — مراجعة يدوية",
}
