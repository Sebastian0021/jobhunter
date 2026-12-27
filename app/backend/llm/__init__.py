"""Hermes Agent (OpenCode Go subscription) headless client and batch scoring services."""

from app.backend.llm.hermes_client import (
    HermesClient,
    HermesExecutionError,
    LlmPolicyError,
    UtcExclusionWindowError,
    build_sanitized_subprocess_env,
    extract_json_object,
    is_in_excluded_utc_window,
    load_production_skill,
    score_pending_matches,
)

__all__ = [
    "HermesClient",
    "HermesExecutionError",
    "LlmPolicyError",
    "UtcExclusionWindowError",
    "build_sanitized_subprocess_env",
    "extract_json_object",
    "is_in_excluded_utc_window",
    "load_production_skill",
    "score_pending_matches",
]
