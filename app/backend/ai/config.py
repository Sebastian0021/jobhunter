"""Per-user native AI configuration, provider presets, validation, and 0o600 YAML storage."""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, field_validator

from app.shared.config import (
    EnvSettings,
    _atomic_write_private_yaml,
    _load_yaml_mapping,
    _validate_user_id_slug,
)
from app.shared.contracts import FORBIDDEN_FAST_MODEL_RE, ModelTaskRole, StrictModel

AiProviderKind = Literal[
    "opencode_go_openai",
    "opencode_go_anthropic",
    "openai_compatible",
    "anthropic",
]
AiEngineKind = Literal["native", "hermes", "mock"]
AiTaskRole = ModelTaskRole | Literal["chat"]


class AiConfigurationError(ValueError):
    """Raised when per-user AI settings are incomplete, unsafe, or invalid."""


class AiExecutionError(RuntimeError):
    """Raised when a native LLM call fails (messages must never include raw API keys)."""


class AiProviderPresetView(StrictModel):
    id: AiProviderKind
    label: str
    protocol: Literal["openai", "anthropic"]
    default_base_url: str
    requires_session_header: bool
    description: str


AI_PROVIDER_PRESETS: tuple[AiProviderPresetView, ...] = (
    AiProviderPresetView(
        id="opencode_go_openai",
        label="OpenCode Go (OpenAI-compatible)",
        protocol="openai",
        default_base_url="https://opencode.ai/inference/go/openai/v1",
        requires_session_header=True,
        description="Endpoint recomendado de OpenCode Go con protocolo OpenAI y header de sesión.",
    ),
    AiProviderPresetView(
        id="opencode_go_anthropic",
        label="OpenCode Go (Anthropic-compatible)",
        protocol="anthropic",
        default_base_url="https://opencode.ai/inference/go/anthropic",
        requires_session_header=True,
        description="Endpoint de OpenCode Go con protocolo Anthropic y header de sesión.",
    ),
    AiProviderPresetView(
        id="openai_compatible",
        label="OpenAI / Compatible (OpenRouter, Ollama, Groq)",
        protocol="openai",
        default_base_url="",
        requires_session_header=False,
        description="Cualquier API compatible con OpenAI. Permite endpoints locales sin clave.",
    ),
    AiProviderPresetView(
        id="anthropic",
        label="Anthropic (Claude directo)",
        protocol="anthropic",
        default_base_url="https://api.anthropic.com",
        requires_session_header=False,
        description="API oficial de Anthropic para modelos Claude.",
    ),
)

_PRESETS_BY_ID: dict[AiProviderKind, AiProviderPresetView] = {
    preset.id: preset for preset in AI_PROVIDER_PRESETS
}
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _validate_base_url_value(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        msg = "La URL base debe comenzar con http:// o https:// e incluir un host válido."
        raise ValueError(msg)
    return cleaned


def _validate_model_value(value: str, *, allow_empty: bool) -> str:
    cleaned = value.strip()
    if not cleaned:
        if allow_empty:
            return ""
        msg = "El identificador de modelo no puede estar vacío."
        raise ValueError(msg)
    if FORBIDDEN_FAST_MODEL_RE.search(cleaned):
        msg = f"Variante de modelo Fast prohibida: {cleaned!r}."
        raise ValueError(msg)
    return cleaned


class UserAiSettings(StrictModel):
    schema_version: Literal[1] = 1
    enabled: bool = False
    provider: AiProviderKind = "opencode_go_openai"
    base_url: str = ""
    api_key: str = ""
    default_model: str = "glm-5.3"
    scoring_model: str = ""
    tailoring_model: str = ""
    chat_model: str = ""
    timeout_seconds: int = Field(default=120, ge=10, le=300)

    @field_validator("base_url")
    @classmethod
    def _check_base_url(cls, value: str) -> str:
        return _validate_base_url_value(value)

    @field_validator("default_model")
    @classmethod
    def _check_default_model(cls, value: str) -> str:
        return _validate_model_value(value, allow_empty=False)

    @field_validator("scoring_model", "tailoring_model", "chat_model")
    @classmethod
    def _check_optional_model(cls, value: str) -> str:
        return _validate_model_value(value, allow_empty=True)


class AiSettingsPublicView(StrictModel):
    enabled: bool
    provider: AiProviderKind
    base_url: str
    effective_base_url: str
    has_api_key: bool
    api_key_masked: str
    requires_session_header: bool
    default_model: str
    scoring_model: str
    tailoring_model: str
    chat_model: str
    timeout_seconds: int
    active_engine: AiEngineKind
    provider_presets: list[AiProviderPresetView]


class AiSettingsUpdateRequest(StrictModel):
    enabled: bool
    provider: AiProviderKind
    base_url: str = ""
    api_key: str | None = None
    clear_api_key: bool = False
    default_model: str
    scoring_model: str = ""
    tailoring_model: str = ""
    chat_model: str = ""
    timeout_seconds: int = Field(default=120, ge=10, le=300)


class AiConnectionTestRequest(StrictModel):
    provider: AiProviderKind | None = None
    base_url: str | None = None
    api_key: str | None = None
    clear_api_key: bool = False
    default_model: str | None = None
    timeout_seconds: int | None = Field(default=None, ge=10, le=300)


class AiConnectionTestResult(StrictModel):
    ok: bool
    provider: AiProviderKind
    model_used: str
    effective_base_url: str
    latency_ms: int = Field(ge=0)
    reply_preview: str = ""
    error_detail: str = ""


class AiModelOptionView(StrictModel):
    id: str
    label: str
    featured: bool = False
    description: str = ""


class AiModelsListResponse(StrictModel):
    provider: AiProviderKind
    models: list[AiModelOptionView]
    source: Literal["live", "fallback"]
    warning: str = ""


def get_provider_preset(provider: AiProviderKind) -> AiProviderPresetView:
    """Return preset metadata for a configured provider kind."""
    return _PRESETS_BY_ID[provider]


def mask_api_key(raw_key: str) -> str:
    """Return a non-reversible masked preview of an API key."""
    cleaned = raw_key.strip()
    if not cleaned:
        return ""
    if len(cleaned) < 8:
        return "••••"
    prefix = cleaned[:3] if len(cleaned) >= 10 else cleaned[:2]
    return f"{prefix}••••{cleaned[-4:]}"


def sanitize_error_message(message: str, api_key: str) -> str:
    """Scrub any accidental occurrence of the raw API key from error details."""
    secret = api_key.strip()
    if not secret:
        return message
    return message.replace(secret, "[REDACTED]")


def is_local_base_url(url: str) -> bool:
    """Return True when url points to a loopback local server such as Ollama."""
    cleaned = url.strip()
    if not cleaned:
        return False
    parsed = urlparse(cleaned)
    return parsed.scheme in {"http", "https"} and (parsed.hostname or "").lower() in _LOCAL_HOSTS


def resolve_effective_base_url(settings: UserAiSettings) -> str:
    """Resolve user override base_url or the preset's default URL."""
    override = settings.base_url.strip()
    if override:
        return override
    return get_provider_preset(settings.provider).default_base_url


def resolve_model_for_role(settings: UserAiSettings, role: AiTaskRole) -> str:
    """Resolve role-specific model override with fallback to default_model."""
    role_map: dict[str, str] = {
        ModelTaskRole.SCORING.value: settings.scoring_model,
        ModelTaskRole.TAILORING.value: settings.tailoring_model,
        "chat": settings.chat_model,
    }
    role_key = role.value if isinstance(role, ModelTaskRole) else role
    chosen = role_map.get(role_key, "").strip() or settings.default_model.strip()
    return _validate_model_value(chosen, allow_empty=False)


def _ai_settings_yaml_path(env: EnvSettings, user_id: str) -> Path:
    validated = _validate_user_id_slug(user_id)
    return env.jobhunter_data_dir / "users" / validated / "ai_settings.yaml"


def load_user_ai_settings(env: EnvSettings, user_id: str) -> UserAiSettings:
    """Load data/users/<user_id>/ai_settings.yaml, returning safe defaults if missing."""
    path = _ai_settings_yaml_path(env, user_id)
    if not path.is_file():
        return UserAiSettings()
    return UserAiSettings.model_validate(_load_yaml_mapping(path))


def save_user_ai_settings(env: EnvSettings, user_id: str, settings: UserAiSettings) -> Path:
    """Atomically persist data/users/<user_id>/ai_settings.yaml with 0o600 permissions."""
    path = _ai_settings_yaml_path(env, user_id)
    validated = UserAiSettings.model_validate(settings)
    _atomic_write_private_yaml(path, validated.model_dump(mode="json"))
    return path


def apply_ai_settings_update(
    existing: UserAiSettings,
    update: AiSettingsUpdateRequest,
) -> UserAiSettings:
    """Merge an update request preserving existing.api_key unless replaced or cleared."""
    if update.clear_api_key:
        next_api_key = ""
    elif update.api_key is not None and update.api_key.strip():
        next_api_key = update.api_key.strip()
    else:
        next_api_key = existing.api_key

    return UserAiSettings(
        schema_version=1,
        enabled=update.enabled,
        provider=update.provider,
        base_url=update.base_url,
        api_key=next_api_key,
        default_model=update.default_model,
        scoring_model=update.scoring_model,
        tailoring_model=update.tailoring_model,
        chat_model=update.chat_model,
        timeout_seconds=update.timeout_seconds,
    )


def apply_connection_test_overrides(
    existing: UserAiSettings,
    override: AiConnectionTestRequest,
) -> UserAiSettings:
    """Build transient settings for connection testing without mutating disk state."""
    return apply_ai_settings_update(
        existing,
        AiSettingsUpdateRequest(
            enabled=existing.enabled,
            provider=override.provider if override.provider is not None else existing.provider,
            base_url=override.base_url if override.base_url is not None else existing.base_url,
            api_key=override.api_key,
            clear_api_key=override.clear_api_key,
            default_model=(
                override.default_model
                if override.default_model is not None
                else existing.default_model
            ),
            scoring_model=existing.scoring_model,
            tailoring_model=existing.tailoring_model,
            chat_model=existing.chat_model,
            timeout_seconds=(
                override.timeout_seconds
                if override.timeout_seconds is not None
                else existing.timeout_seconds
            ),
        ),
    )


def to_public_ai_settings_view(
    settings: UserAiSettings,
    *,
    env: EnvSettings,
) -> AiSettingsPublicView:
    """Build a secret-free API view of a user's AI settings."""
    preset = get_provider_preset(settings.provider)
    effective_url = resolve_effective_base_url(settings)
    has_key = bool(settings.api_key.strip())
    native_ready = settings.enabled and (has_key or is_local_base_url(effective_url))

    if env.llm_provider == "mock":
        active_engine: AiEngineKind = "mock"
    elif native_ready:
        active_engine = "native"
    else:
        active_engine = "hermes"

    return AiSettingsPublicView(
        enabled=settings.enabled,
        provider=settings.provider,
        base_url=settings.base_url,
        effective_base_url=effective_url,
        has_api_key=has_key,
        api_key_masked=mask_api_key(settings.api_key),
        requires_session_header=preset.requires_session_header,
        default_model=settings.default_model,
        scoring_model=settings.scoring_model,
        tailoring_model=settings.tailoring_model,
        chat_model=settings.chat_model,
        timeout_seconds=settings.timeout_seconds,
        active_engine=active_engine,
        provider_presets=list(AI_PROVIDER_PRESETS),
    )
