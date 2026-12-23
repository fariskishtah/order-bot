from __future__ import annotations

import sys

from ..config import Settings
from ..db import Database
from .base import AnalysisContext, AnalysisResult, Extraction, ScreenshotAnalyzer
from .simulation import SCENARIOS, SimulationAnalyzer

__all__ = ["AnalysisContext", "AnalysisResult", "Extraction", "ScreenshotAnalyzer", "SCENARIOS", "build_analyzer"]


def build_analyzer(settings: Settings, db: Database) -> ScreenshotAnalyzer:
    if settings.analysis_mode == "anthropic":
        from .anthropic_vision import AnthropicVisionAnalyzer

        return AnthropicVisionAnalyzer(settings.anthropic_api_key, settings.vision_model, settings.vision_timeout_seconds)
    if settings.analysis_mode == "local" and sys.platform != "darwin":
        from .server_ocr import ServerOcrAnalyzer

        return ServerOcrAnalyzer()
    if settings.analysis_mode == "local":
        from .local_ocr import LocalOcrAnalyzer

        return LocalOcrAnalyzer()
    return SimulationAnalyzer(db)
