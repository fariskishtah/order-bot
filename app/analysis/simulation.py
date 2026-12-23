"""SIMULATION MODE (default).

Returns pre-defined extraction values for a scenario the presenter selected in the
demo-control panel. The uploaded image is NOT read. The admin UI labels every
result from this adapter as "Demo: simulated extraction".
"""

from __future__ import annotations

import secrets
from datetime import timedelta

from ..config import CAIRO
from ..db import Database, utcnow
from .base import AnalysisContext, AnalysisResult, Extraction

SCENARIO_SETTING_KEY = "simulation_scenario"

# The seed command stores a prior, already-confirmed proof with this reference, so the
# "reused reference" scenario is caught by the normal database duplicate check.
SEEDED_REUSED_REFERENCE = "IPN-DEMO-770031"

SCENARIOS: dict[str, dict[str, str]] = {
    "matching": {
        "label_ar": "١. بيانات تحويل مطابقة",
        "label_en": "Matching transfer details",
        "fixture": "01_matching_transfer.png",
    },
    "amount_low": {
        "label_ar": "٢. مبلغ أقل من العربون",
        "label_en": "Amount below the required deposit",
        "fixture": "02_amount_below_deposit.png",
    },
    "wrong_recipient": {
        "label_ar": "٣. مستلم غلط",
        "label_en": "Wrong recipient",
        "fixture": "03_wrong_recipient.png",
    },
    "unreadable": {
        "label_ar": "٤. صورة غير مقروءة",
        "label_en": "Unreadable screenshot",
        "fixture": "04_unreadable.png",
    },
    "reused_reference": {
        "label_ar": "٥. رقم عملية مستخدم قبل كده",
        "label_en": "Reused transaction reference",
        "fixture": "05_reused_reference.png",
    },
}


def scenario_extraction(scenario: str, ctx: AnalysisContext) -> Extraction:
    when = (utcnow() - timedelta(minutes=2)).astimezone(CAIRO).isoformat(timespec="minutes")
    deposit_egp = ctx.deposit_piastres / 100
    fresh_ref = f"IPN-SIM-{secrets.randbelow(10**6):06d}"
    note = "DEMO: simulated values selected by the presenter; the image was not read."
    if scenario == "matching":
        return Extraction(amount_egp=deposit_egp, transfer_datetime=when, recipient=ctx.expected_recipient,
                          transaction_reference=fresh_ref, readable=True, notes=[note])
    if scenario == "amount_low":
        return Extraction(amount_egp=max(deposit_egp - 50, 1), transfer_datetime=when, recipient=ctx.expected_recipient,
                          transaction_reference=fresh_ref, readable=True, notes=[note])
    if scenario == "wrong_recipient":
        return Extraction(amount_egp=deposit_egp, transfer_datetime=when, recipient="perfume.outlet.eg@instapay",
                          transaction_reference=fresh_ref, readable=True, notes=[note])
    if scenario == "unreadable":
        return Extraction(readable=False, notes=[note, "Image too blurry to read any field."])
    if scenario == "reused_reference":
        return Extraction(amount_egp=deposit_egp, transfer_datetime=when, recipient=ctx.expected_recipient,
                          transaction_reference=SEEDED_REUSED_REFERENCE, readable=True, notes=[note])
    raise ValueError(f"unknown scenario {scenario!r}")


class SimulationAnalyzer:
    mode = "simulation"

    def __init__(self, db: Database):
        self.db = db

    def current_scenario(self) -> str | None:
        value = self.db.get_setting(SCENARIO_SETTING_KEY)
        return value if value in SCENARIOS else None

    def analyze(self, image_bytes: bytes, media_type: str, ctx: AnalysisContext) -> AnalysisResult:
        scenario = self.current_scenario()
        if scenario is None:
            # The presenter must pick a scenario explicitly; otherwise nothing is invented.
            return AnalysisResult(mode=self.mode, status="not_configured",
                                  error="No simulation scenario selected in the demo-control panel.")
        return AnalysisResult(mode=self.mode, status="ok", scenario=scenario,
                              extraction=scenario_extraction(scenario, ctx))
