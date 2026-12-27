"""Deterministic anti-hallucination CV gate and offline RenderCV PDF runner."""

from app.backend.cv_engine.qa_cv_gate import (
    CvHallucinationError,
    QaGateReport,
    QaViolation,
    assert_tailored_cv_valid,
    extract_numeric_tokens,
    validate_tailored_cv,
)

__all__ = [
    "CvHallucinationError",
    "QaGateReport",
    "QaViolation",
    "assert_tailored_cv_valid",
    "extract_numeric_tokens",
    "validate_tailored_cv",
]
