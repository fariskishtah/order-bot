"""Screenshot-analysis interface.

An analyzer *extracts* what a screenshot claims. It never decides whether money
arrived; the deterministic rules and, finally, a staff member do that.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, Field


class Extraction(BaseModel):
    """Fields read from a transfer screenshot. Missing or unreadable values are null."""

    amount_egp: float | None = Field(default=None, description="Transferred amount in EGP, or null")
    transfer_datetime: str | None = Field(
        default=None,
        description="ISO-8601 date-time with UTC offset if the screenshot shows one; without offset if the timezone is not shown; null if absent",
    )
    recipient: str | None = Field(default=None, description="Recipient InstaPay address, else mobile number, else account name, exactly as shown, or null")
    transaction_reference: str | None = Field(default=None, description="Transaction / reference number exactly as shown, or null")
    transfer_status: Literal["success", "pending", "failed"] | None = Field(
        default=None, description="Transfer state shown. A screen that still has a Confirm button is pending. Null if not shown")
    readable: bool = Field(default=False, description="True only if this is a legible transfer receipt")
    notes: list[str] = Field(default_factory=list, description="Short neutral observations, e.g. which fields were unclear")


@dataclass
class AnalysisContext:
    order_number: str
    deposit_piastres: int
    order_created_at: datetime
    expected_recipient: str


@dataclass
class AnalysisResult:
    mode: str                     # "simulation" | "local" | "anthropic"
    status: str                   # "ok" | "failed" | "not_configured"
    extraction: Extraction | None = None
    error: str | None = None
    scenario: str | None = None
    labels: list[str] = field(default_factory=list)


class ScreenshotAnalyzer(Protocol):
    mode: str

    def analyze(self, image_bytes: bytes, media_type: str, ctx: AnalysisContext) -> AnalysisResult: ...
