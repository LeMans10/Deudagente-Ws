"""Módulo de IA multimodal con Google Gemini (`google-genai`)."""

from app.ai.extractor import DEFAULT_GEMINI_MODEL, FinancialExtractor, build_system_instruction
from app.ai.schemas import (
    ExtractedMovement,
    ExtractedReminder,
    ExtractionResult,
    IntentType,
    OcrCaptureData,
    extraction_json_schema,
)

__all__ = [
    "DEFAULT_GEMINI_MODEL",
    "ExtractedMovement",
    "ExtractedReminder",
    "ExtractionResult",
    "FinancialExtractor",
    "IntentType",
    "OcrCaptureData",
    "build_system_instruction",
    "extraction_json_schema",
]
