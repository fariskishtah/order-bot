"""Runs the synthetic dataset through the same reading, rules and confirmation code customers use.

    python -m app.dataset          prints accuracy and writes dataset/results.csv
Uses a temporary database and sends nothing.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import tempfile
from collections import Counter
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from . import orders as O
from .analysis.base import AnalysisResult
from .analysis.local_ocr import extract_fields, read_images
from .config import CAIRO, PROJECT_ROOT, Settings, load_settings
from .db import Database
from .notifier import Notifier
from .proofs import handle_proof_upload
from .settlement import parse_bank_sms, record_transfer

ROOT = PROJECT_ROOT / "dataset"


class _Silent:
    async def send(self, chat_id, text, reply_markup=None):
        return 1


class _AlreadyRead:
    """Hands back the text the on-device model read for each image in one batch."""

    mode = "local"

    def __init__(self, by_hash: dict):
        self.by_hash = by_hash

    def analyze(self, image_bytes, media_type, ctx):
        extraction = extract_fields(self.by_hash[hashlib.sha256(image_bytes).hexdigest()]["lines"])
        return AnalysisResult(mode=self.mode, status="ok", extraction=extraction)


def _rows(name: str) -> list[dict]:
    with (ROOT / name).open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


async def check(settings: Settings) -> dict:
    labels = _rows("labels.csv")
    paths = [ROOT / r["file"] for r in labels]
    read = await asyncio.to_thread(read_images, paths)
    images = [p.read_bytes() for p in paths]
    analyzer = _AlreadyRead({hashlib.sha256(b).hexdigest(): r for b, r in zip(images, read, strict=True)})
    items = []
    with tempfile.TemporaryDirectory() as tmp:
        s = replace(settings, data_dir=Path(tmp), auto_confirm=True, max_failed_attempts=2)
        s.ensure_dirs()
        db = Database(s.db_path)
        db.init_schema()
        notifier = Notifier(db, _Silent())
        for message in _rows("bank_sms.csv"):
            record_transfer(db, **parse_bank_sms(message["sms_text"]))
        for n, (label, image) in enumerate(zip(labels, images, strict=True), 1):
            order = O.create_order(db, s, "Dataset customer", "01012345678", "Dataset address", {s.shop.products[0].sku: 1})
            created = datetime.fromisoformat(label["order_created_at"]).replace(tzinfo=CAIRO).isoformat()
            with db.transaction() as conn:
                conn.execute("UPDATE orders SET created_at = ? WHERE id = ?", (created, order["id"]))
            O.bind_order(db, order["start_token"], n, n, None)
            outcome = await handle_proof_upload(db, s, analyzer, notifier, order_id=order["id"], telegram_user_id=n, chat_id=n,
                                                image_bytes=image)
            status = O.get_order(db, order["id"])["status"]
            decision = ("confirm" if status == "CONFIRMED" else "ask_again" if status == "AWAITING_PROOF"
                        else "wait_for_money" if outcome.result == "match" else "staff")
            got = db.one("SELECT txn_ref_normalized AS ref FROM payment_proofs WHERE id = ?", (outcome.proof_id,))["ref"]
            items.append({"order_id": label["order_id"], "case": label["case"], "expected": label["expected_decision"],
                          "decision": decision, "correct": decision == label["expected_decision"],
                          "reference_read_correctly": got == label["reference"]})
    readable = [i for i in items if i["case"] != "unreadable"]
    return {"summary": {
        "receipts": len(items), "decisions": dict(Counter(i["decision"] for i in items)),
        "correct_decisions": sum(i["correct"] for i in items),
        "wrongly_confirmed": sum(i["decision"] == "confirm" and i["expected"] != "confirm" for i in items),
        "references_read": f"{sum(i['reference_read_correctly'] for i in readable)}/{len(readable)}",
    }, "items": items}


def main() -> None:
    result = asyncio.run(check(load_settings()))
    with (ROOT / "results.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(result["items"][0]))
        w.writeheader()
        w.writerows(result["items"])
    for key, value in result["summary"].items():
        print(f"{key}: {value}")
    for (case, decision), n in sorted(Counter((i["case"], i["decision"]) for i in result["items"]).items()):
        print(f"  {case:18} -> {decision:15} {n}")


if __name__ == "__main__":
    main()
