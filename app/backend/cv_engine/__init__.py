"""Deterministic anti-hallucination CV gate and offline RenderCV PDF runner."""

from app.backend.cv_engine.qa_cv_gate import (
    CvHallucinationError,
    QaGateReport,
    QaViolation,
    assert_tailored_cv_valid,
    extract_numeric_tokens,
    validate_tailored_cv,
)
from app.backend.cv_engine.rendercv_runner import (
    RenderCvExecutionError,
    RenderedCvArtifact,
    build_rendercv_yaml_dict,
    normalize_rendercv_locale,
    prepare_tailored_cv_for_job,
    render_validated_cv_pdf,
    resolve_rendercv_theme,
)

__all__ = [
    "CvHallucinationError",
    "QaGateReport",
    "QaViolation",
    "RenderCvExecutionError",
    "RenderedCvArtifact",
    "assert_tailored_cv_valid",
    "build_rendercv_yaml_dict",
    "extract_numeric_tokens",
    "normalize_rendercv_locale",
    "prepare_tailored_cv_for_job",
    "render_validated_cv_pdf",
    "resolve_rendercv_theme",
    "validate_tailored_cv",
]
