"""Payment-proof intake: validate, store privately, hash, analyze, check, route.

Nothing read from a screenshot confirms an order. The best possible outcome here is
NEEDS_REVIEW with "Screenshot details match — payment receipt still requires
staff verification." With AUTO_CONFIRM on, settlement.py then confirms it if the bank
reported the same transfer.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import re
import secrets
import sqlite3
import warnings
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from PIL import Image

from . import messages_ar as M
from . import orders as O
from . import rules as R
from .analysis import AnalysisContext, AnalysisResult, ScreenshotAnalyzer
from .analysis.local_ocr import clean
from .config import Settings
from .db import Database, add_audit, now_iso, parse_iso, utcnow
from .matching import UNDECIDED, already_counted, still_due
from .money import format_egp
from .notifier import Notifier
from .settlement import count_typed_number, settle, tell_confirmed, tell_part_payment
from .states import InvalidTransition, OrderStatus, reopen_expired, transition

log = logging.getLogger(__name__)
S = OrderStatus

ALLOWED_FORMATS = {"JPEG": ("image/jpeg", "jpg"), "PNG": ("image/png", "png"), "WEBP": ("image/webp", "webp")}
MAX_PIXELS = 40_000_000
MAX_PROOFS = 8  # per order; after that only staff continue
STUCK_AFTER = timedelta(minutes=5)


class ImageRejected(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason  # "too_large" | "invalid"


def validate_image(data: bytes, max_bytes: int) -> tuple[str, str]:
    """Check size and the *actual* format (not the filename / claimed MIME). Returns (media_type, ext)."""
    if len(data) == 0:
        raise ImageRejected("invalid")
    if len(data) > max_bytes:
        raise ImageRejected("too_large")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as img:
                fmt = img.format
                width, height = img.size
                img.verify()
    except Exception as exc:  # noqa: BLE001 - any decode problem means "not a usable image"
        raise ImageRejected("invalid") from exc
    if fmt not in ALLOWED_FORMATS or width * height > MAX_PIXELS:
        raise ImageRejected("invalid")
    return ALLOWED_FORMATS[fmt]


@dataclass
class UploadOutcome:
    kind: str   # processed | same_image | order_confirmed | order_cancelled | under_review | processing | not_ready | rejected_image
    order_number: str
    proof_id: int | None = None
    result: str | None = None


async def handle_proof_upload(
    db: Database,
    settings: Settings,
    analyzer: ScreenshotAnalyzer,
    notifier: Notifier,
    *,
    order_id: int,
    telegram_user_id: int,
    chat_id: int,
    image_bytes: bytes,
    reply_markup: Any = None,
) -> UploadOutcome:
    order = db.one("SELECT * FROM orders WHERE id = ?", (order_id,))
    binding = db.one("SELECT * FROM telegram_bindings WHERE order_id = ?", (order_id,))
    if order is None or binding is None or binding["telegram_user_id"] != telegram_user_id:
        raise PermissionError("order is not bound to this Telegram user")
    number = order["order_number"]

    async def say(kind: str, text: str, dedupe_key: str | None = None) -> None:
        await notifier.notify(order_id, chat_id, kind, text, dedupe_key=dedupe_key, reply_markup=reply_markup)

    # 1. Validate the image before touching order state.
    try:
        media_type, ext = validate_image(image_bytes, settings.max_upload_bytes)
    except ImageRejected as exc:
        text = M.UNSUPPORTED_FILE.format(max_mb=settings.max_upload_bytes // (1024 * 1024)) if exc.reason == "too_large" else M.INVALID_IMAGE
        await say("image_rejected", text)
        return UploadOutcome("rejected_image", number)
    sha256 = hashlib.sha256(image_bytes).hexdigest()

    # 2. Claim the order for processing (atomic), or return an existing result.
    with db.transaction() as conn:
        existing = conn.execute("SELECT * FROM payment_proofs WHERE order_id = ? AND sha256 = ?", (order_id, sha256)).fetchone()
        status = conn.execute("SELECT status FROM orders WHERE id = ?", (order_id,)).fetchone()["status"]
        if status == S.CANCELLED and existing is None and reopen_expired(conn, order_id):
            status = S.AWAITING_PROOF
        in_review = status == S.NEEDS_REVIEW
        photos = conn.execute("SELECT COUNT(*) AS n FROM payment_proofs WHERE order_id = ?", (order_id,)).fetchone()["n"]
        if status == S.CONFIRMED:
            blocked = "order_confirmed"
        elif status == S.CANCELLED:
            blocked = "order_cancelled"
        elif existing is not None:
            blocked = "same_image"
        elif photos >= MAX_PROOFS:
            blocked = "under_review"
            if status == S.AWAITING_PROOF:
                for step in (S.PROCESSING_PROOF, S.NEEDS_REVIEW):
                    transition(conn, order_id, step)
                conn.execute("UPDATE orders SET needs_staff_contact = 1, failed_attempts = MAX(failed_attempts, ?) WHERE id = ?",
                             (settings.max_failed_attempts, order_id))
                add_audit(conn, order_id, "system", "too_many_photos", photos=photos)
        elif status == S.PROCESSING_PROOF:
            blocked = "processing"
        elif status not in (S.AWAITING_PROOF, S.NEEDS_REVIEW):
            blocked = "not_ready"
        else:
            blocked = None
            if in_review:  # a second picture, often of a second transfer
                transition(conn, order_id, S.AWAITING_PROOF)
            transition(conn, order_id, S.PROCESSING_PROOF, expected_from={S.AWAITING_PROOF})
            stored_filename = f"{secrets.token_hex(16)}.{ext}"
            (settings.uploads_dir / stored_filename).write_bytes(image_bytes)
            cur = conn.execute(
                "INSERT INTO payment_proofs(order_id, telegram_user_id, stored_filename, media_type, size_bytes, sha256, "
                "analysis_mode, analysis_status, created_at) VALUES (?,?,?,?,?,?,?, 'pending', ?)",
                (order_id, telegram_user_id, stored_filename, media_type, len(image_bytes), sha256, analyzer.mode, now_iso()),
            )
            proof_id = cur.lastrowid
            add_audit(conn, order_id, "customer", "proof_received", proof_id=proof_id, sha256=sha256,
                      size_bytes=len(image_bytes), media_type=media_type)

    if blocked == "same_image":
        # Same image, same order: return the stored result; at most one acknowledgement per proof.
        await say("same_image", M.SAME_IMAGE_AGAIN.format(order_number=number), dedupe_key=f"same_image:{existing['id']}")
        return UploadOutcome("same_image", number, existing["id"], existing["overall_result"])
    if blocked:
        text = {
            "order_confirmed": M.ALREADY_CONFIRMED, "order_cancelled": M.ORDER_CANCELLED,
            "under_review": M.ALREADY_UNDER_REVIEW, "processing": M.STILL_PROCESSING, "not_ready": M.NO_ACTIVE_ORDER,
        }[blocked]
        await say(blocked, text.format(order_number=number))
        return UploadOutcome(blocked, number)

    await say("proof_received", M.RECEIVED.format(order_number=number), dedupe_key=f"received:{proof_id}")

    # 3. Analyze outside the DB transaction (may call an external API).
    ctx = AnalysisContext(
        order_number=number,
        deposit_piastres=order["deposit_piastres"],
        order_created_at=parse_iso(order["created_at"]),
        expected_recipient=settings.expected_recipients[0] if settings.expected_recipients else "",
    )
    try:
        analysis = await asyncio.to_thread(analyzer.analyze, image_bytes, media_type, ctx)
    except Exception as exc:  # noqa: BLE001 - never lose the proof because analysis crashed
        log.exception("Analyzer crashed")
        analysis = AnalysisResult(mode=analyzer.mode, status="failed", error=f"Analyzer crashed: {type(exc).__name__}")

    # 4. Run rules, persist, and route - one transaction so duplicate checks cannot race.
    with db.transaction() as conn:
        result, checks, next_status, attempts = _evaluate_and_persist(conn, settings, order, proof_id, sha256, analysis, in_review)

    # 5. If the bank already reported this money, say only that: not that the picture was unclear or wrong.
    if number in await settle(db, settings, notifier):
        return UploadOutcome("processed", number, proof_id, result)
    with db.transaction() as conn:
        proof = conn.execute("SELECT * FROM payment_proofs WHERE id = ?", (proof_id,)).fetchone()
        known = proof["review_status"] in UNDECIDED and already_counted(conn, order_id, proof)
        if known:
            conn.execute("UPDATE payment_proofs SET review_status='PART_PAYMENT', reviewed_at=? WHERE id=?", (now_iso(), proof_id))
            if next_status == S.NEEDS_REVIEW and not in_review:
                transition(conn, order_id, S.AWAITING_PROOF)
    if known:
        await tell_part_payment(db, settings, notifier, order_id, again=f":{proof_id}")
    if known or proof["review_status"] == "PART_PAYMENT":  # then settle told the customer what is left to pay
        return UploadOutcome("processed", number, proof_id, result)

    # 6. Otherwise tell the customer what happens next.
    if next_status == S.NEEDS_REVIEW:
        staff_assist = result in (R.MISMATCH, R.UNREADABLE)
        await say("staff_assist" if staff_assist else "under_review",
                  M.STAFF_ASSIST if staff_assist else M.NEEDS_REVIEW, dedupe_key=f"routed:{proof_id}")
    elif _is_a_part(settings, result, checks):
        short = next(c for c in checks if c.key == "amount").customer_detail
        await say("part_seen", M.PART_SEEN.format(**short), dedupe_key=f"routed:{proof_id}")
    elif result == R.INCOMPLETE:
        await say("full_receipt_requested", M.FULL_RECEIPT_NEEDED, dedupe_key=f"routed:{proof_id}")
    elif result == R.UNREADABLE:
        await say("unclear_image", M.UNCLEAR_IMAGE, dedupe_key=f"routed:{proof_id}")
    else:
        reasons = [M.MISMATCH_REASONS[c.key].format(**c.customer_detail, shop=settings.shop.name) for c in checks
                   if c.key in R.CLEAR_MISMATCH_KEYS and c.outcome == R.FAIL]
        text = M.MISMATCH_INTRO + "\n" + "\n".join(f"• {r}" for r in reasons) + "\n\n" + M.MISMATCH_OUTRO
        await say("mismatch", text, dedupe_key=f"routed:{proof_id}")
    return UploadOutcome("processed", number, proof_id, result)


_TYPED_REFERENCE = re.compile(r"(?<!\d)\d{10,16}(?!\d)")
MOST_WRONG_NUMBERS = 5  # per order


async def add_typed_reference(db: Database, settings: Settings, notifier: Notifier, order_id: int, text: str) -> str | None:
    """The customer typed the transfer's number instead of sending a picture of it. None when the text is something else.

    The number proves nothing by itself: it finds money that the bank reported. After a few wrong ones only a picture helps, so nobody can guess."""
    numbers = [n for n in _TYPED_REFERENCE.findall(clean(text)) if not re.fullmatch(r"(?:20|0)?1[0125]\d{8}", n)]
    order = db.one("SELECT * FROM orders WHERE id = ?", (order_id,))
    if len(numbers) != 1 or len(text) > 80 or order is None or order["status"] not in (S.AWAITING_PROOF, S.NEEDS_REVIEW):
        return None
    reference = R.normalize_reference(numbers[0])
    with db.transaction() as conn:
        money = conn.execute("SELECT order_id FROM received_transfers WHERE reference_norm = ?", (reference,)).fetchone()
        if money and money["order_id"] == order_id:  # typed twice
            paid = O.money_received(db, order_id)
            return M.PART_PAYMENT.format(received=format_egp(paid), due=format_egp(max(order["deposit_piastres"] - paid, 0)))
        if (money and money["order_id"]) or conn.execute("SELECT 1 FROM payment_proofs WHERE txn_ref_normalized = ? AND order_id != ?",
                                                         (reference, order_id)).fetchone():
            add_audit(conn, order_id, "customer", "typed_reference_already_used")
            return M.REFERENCE_USED
        proof = conn.execute("SELECT * FROM payment_proofs WHERE order_id = ? ORDER BY id DESC LIMIT 1", (order_id,)).fetchone()
        waiting_picture = proof is not None and proof["review_status"] in UNDECIDED
        if waiting_picture and proof["txn_ref_normalized"] is None:
            conn.execute("UPDATE payment_proofs SET txn_ref_normalized = ? WHERE id = ?", (reference, proof["id"]))
            add_audit(conn, order_id, "customer", "reference_typed", proof_id=proof["id"])
        elif not waiting_picture:
            wrong = conn.execute("SELECT COUNT(*) AS n FROM audit_events WHERE order_id = ? AND event_type IN ('typed_number_unknown', "
                                 "'typed_reference_already_used')", (order_id,)).fetchone()["n"]
            due = count_typed_number(conn, settings, order, reference) if wrong < MOST_WRONG_NUMBERS else None
            if due is None:
                add_audit(conn, order_id, "customer", "typed_number_unknown")
                return M.REFERENCE_NEEDS_PHOTO
    confirmed = order["order_number"] in await settle(db, settings, notifier)  # without a picture: the rest may be there already
    if waiting_picture:
        return "" if confirmed else M.REFERENCE_SAVED
    if not due:
        await tell_confirmed(db, notifier, order_id)
    elif not confirmed:
        await tell_part_payment(db, settings, notifier, order_id)
    return ""


def _evaluate_and_persist(conn: sqlite3.Connection, settings: Settings, order: sqlite3.Row, proof_id: int,
                          sha256: str, analysis: AnalysisResult, in_review: bool = False) -> tuple[str, list[R.CheckResult], OrderStatus, int]:
    order_id = order["id"]
    rctx = R.RuleContext(
        order_id=order_id,
        order_created_at=parse_iso(order["created_at"]),
        deposit_piastres=still_due(conn, order) or order["deposit_piastres"],
        expected_recipients=settings.expected_recipients,
        clock_tolerance=timedelta(minutes=settings.clock_tolerance_minutes),
        image_sha256=sha256,
        now=utcnow(),
    )
    extraction = analysis.extraction if analysis.status == "ok" else None
    if extraction is not None:
        checks = R.run_checks(conn, extraction, rctx)
        result = R.overall_result(checks)
    else:
        checks = R.image_only_checks(conn, rctx)
        reason = analysis.error or "Analysis unavailable."
        checks.insert(0, R.CheckResult("analysis", R.UNCERTAIN, f"لم يتم استخراج البيانات: {reason} — مراجعة يدوية مطلوبة."))
        result = R.FLAGGED if checks[-1].outcome == R.FAIL else R.ANALYSIS_FAILED

    conn.execute(
        "UPDATE payment_proofs SET analysis_mode=?, simulation_scenario=?, analysis_status=?, analysis_error=?, "
        "extraction_json=?, txn_ref_normalized=?, overall_result=? WHERE id=?",
        (
            analysis.mode, analysis.scenario, analysis.status, analysis.error,
            extraction.model_dump_json() if extraction else None,
            R.normalize_reference(extraction.transaction_reference) if extraction else None,
            result, proof_id,
        ),
    )
    conn.executemany(
        "INSERT INTO rule_checks(proof_id, check_key, outcome, explanation) VALUES (?,?,?,?)",
        [(proof_id, c.key, c.outcome, c.explanation) for c in checks],
    )
    add_audit(conn, order_id, "system", "proof_analyzed", proof_id=proof_id, mode=analysis.mode,
              scenario=analysis.scenario, analysis_status=analysis.status, result=result,
              checks={c.key: c.outcome for c in checks})

    attempts = order["failed_attempts"]
    asked_before = conn.execute("SELECT 1 FROM payment_proofs WHERE order_id = ? AND id != ? AND overall_result = ?",
                                (order_id, proof_id, R.INCOMPLETE)).fetchone()
    if _is_a_part(settings, result, checks):  # maybe the first of two transfers, so not a mistake
        next_status = S.AWAITING_PROOF
        conn.execute("UPDATE payment_proofs SET review_status='AUTO_MISMATCH', review_reason=?, reviewed_at=? WHERE id=?",
                     (R.RESULT_LABELS_AR[result], now_iso(), proof_id))
        transition(conn, order_id, next_status, expected_from={S.PROCESSING_PROOF})
    elif result in (R.MISMATCH, R.UNREADABLE):
        attempts += 1
        if attempts >= settings.max_failed_attempts:
            # Stop the loop: keep the proof pending and hand the order to staff.
            next_status = S.NEEDS_REVIEW
            transition(conn, order_id, next_status, expected_from={S.PROCESSING_PROOF},
                       extra_sets={"failed_attempts": attempts, "needs_staff_contact": 1})
            add_audit(conn, order_id, "system", "staff_assistance_needed", failed_attempts=attempts)
        else:
            next_status = S.AWAITING_PROOF
            conn.execute("UPDATE payment_proofs SET review_status='AUTO_MISMATCH', review_reason=?, reviewed_at=? WHERE id=?",
                         (R.RESULT_LABELS_AR[result], now_iso(), proof_id))
            transition(conn, order_id, next_status, expected_from={S.PROCESSING_PROOF},
                       extra_sets={"failed_attempts": attempts})
    elif result == R.INCOMPLETE and not asked_before:  # not the customer's mistake, so not a failed attempt
        next_status = S.AWAITING_PROOF
        conn.execute("UPDATE payment_proofs SET review_status='AUTO_INCOMPLETE', review_reason=?, reviewed_at=? WHERE id=?",
                     (R.RESULT_LABELS_AR[result], now_iso(), proof_id))
        transition(conn, order_id, next_status, expected_from={S.PROCESSING_PROOF})
    else:
        next_status = S.NEEDS_REVIEW
        transition(conn, order_id, next_status, expected_from={S.PROCESSING_PROOF})
    if in_review and next_status != S.NEEDS_REVIEW:  # staff already have this order
        for next_status in (S.PROCESSING_PROOF, S.NEEDS_REVIEW):
            transition(conn, order_id, next_status)
    return result, checks, next_status, attempts


def _is_a_part(settings: Settings, result: str, checks: list[R.CheckResult]) -> bool:
    outcome = {c.key: c.outcome for c in checks}
    return (settings.match_without_reference and result == R.MISMATCH and outcome.get("status") == R.PASS
            and [k for k, v in outcome.items() if v == R.FAIL] == ["amount"])


def recover_stuck(db: Database, now: datetime | None = None) -> list[int]:
    """Orders whose picture was being read when the program stopped. Staff get them, so none waits for ever."""
    before = ((now or utcnow()) - STUCK_AFTER).isoformat(timespec="seconds")
    with db.transaction() as conn:
        rows = conn.execute("SELECT id FROM orders WHERE status = ? AND updated_at <= ?", (str(S.PROCESSING_PROOF), before)).fetchall()
        for row in rows:
            conn.execute("UPDATE payment_proofs SET overall_result = ?, analysis_status = 'failed', analysis_error = 'The program stopped' "
                         "WHERE order_id = ? AND overall_result IS NULL", (R.ANALYSIS_FAILED, row["id"]))
            transition(conn, row["id"], S.NEEDS_REVIEW)
            add_audit(conn, row["id"], "system", "analysis_interrupted")
    return [row["id"] for row in rows]


def delete_old_photos(db: Database, settings: Settings) -> int:
    """Photos show people's names and accounts. What was read from them, and the check for reused pictures, stay in the database."""
    if settings.keep_photos_days <= 0:
        return 0
    before = (utcnow() - timedelta(days=settings.keep_photos_days)).isoformat(timespec="seconds")
    deleted = 0
    for row in db.all("SELECT p.stored_filename FROM payment_proofs p JOIN orders o ON o.id = p.order_id WHERE o.status IN (?, ?) AND o.updated_at < ?",
                      (str(S.CONFIRMED), str(S.CANCELLED), before)):
        file = settings.uploads_dir / row["stored_filename"]
        if file.is_file():
            file.unlink()
            deleted += 1
    return deleted


def load_checks(db: Database, proof_id: int) -> list[sqlite3.Row]:
    return db.all("SELECT * FROM rule_checks WHERE proof_id = ? ORDER BY id", (proof_id,))


def extraction_dict(proof: sqlite3.Row) -> dict | None:
    return json.loads(proof["extraction_json"]) if proof["extraction_json"] else None


__all__ = ["handle_proof_upload", "validate_image", "ImageRejected", "UploadOutcome", "InvalidTransition"]
