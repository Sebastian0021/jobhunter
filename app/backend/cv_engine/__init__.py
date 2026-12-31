"""Deterministic anti-hallucination CV gate and offline RenderCV PDF runner."""

from app.backend.cv_engine.qa_cv_gate import (
    HARD_BLOCK_VIOLATION_CODES,
    CvHallucinationError,
    QaGateReport,
    QaViolation,
    assert_tailored_cv_valid,
    extract_numeric_tokens,
    validate_tailored_cv,
)
from app.backend.cv_engine.rendercv_runner import (
    PreparedCvBundle,
    RenderCvExecutionError,
    RenderedCvArtifact,
    build_rendercv_yaml_dict,
    count_pdf_pages,
    normalize_rendercv_locale,
    prepare_tailored_cv_for_job,
    render_template_preview_pdf,
    render_validated_cv_pdf,
    resolve_rendercv_theme,
)

__all__ = [
    "HARD_BLOCK_VIOLATION_CODES",
    "CvHallucinationError",
    "PreparedCvBundle",
    "QaGateReport",
    "QaViolation",
    "RenderCvExecutionError",
    "RenderedCvArtifact",
    "assert_tailored_cv_valid",
    "build_rendercv_yaml_dict",
    "count_pdf_pages",
    "extract_numeric_tokens",
    "normalize_rendercv_locale",
    "prepare_tailored_cv_for_job",
    "render_template_preview_pdf",
    "render_validated_cv_pdf",
    "resolve_rendercv_theme",
    "validate_tailored_cv",
]
