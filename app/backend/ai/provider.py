"""PydanticAI model and httpx2 client factory for per-user BYOK providers."""

from __future__ import annotations

import re

import httpx2
from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.openai import OpenAIProvider

from app.backend.ai.config import (
    AiConfigurationError,
    AiTaskRole,
    UserAiSettings,
    get_provider_preset,
    is_local_base_url,
    resolve_effective_base_url,
    resolve_model_for_role,
)

OPENCODE_SESSION_HEADER = "x-opencode-session"
LOCAL_NO_KEY_PLACEHOLDER = "local-no-key"
_SESSION_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def _sanitize_session_token(value: str, *, fallback: str, max_len: int = 32) -> str:
    cleaned = _SESSION_SLUG_RE.sub("-", value.strip().lower()).strip("-_")
    return cleaned[:max_len] if cleaned else fallback


def build_opencode_session_id(*, user_id: str, scope: str) -> str:
    """Build a deterministic, sanitized, PII-free session header identifier."""
    safe_user = _sanitize_session_token(user_id, fallback="default", max_len=24)
    safe_scope = _sanitize_session_token(scope, fallback="general", max_len=24)
    return f"jh-{safe_user}-{safe_scope}"


def build_provider_http_client(
    settings: UserAiSettings,
    *,
    session_id: str,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> httpx2.AsyncClient:
    """Build an ``httpx2.AsyncClient`` configured for the selected provider.

    ``pydantic-ai-slim==2.85.0`` (with ``openai==3.77.0`` and ``anthropic==2.25.0``)
    uses ``httpx2.AsyncClient`` and ``httpx2.AsyncBaseTransport`` internally.
    OpenCode Go presets inject the mandatory ``x-opencode-session`` header.
    """
    preset = get_provider_preset(settings.provider)
    headers: dict[str, str] = {}
    if preset.requires_session_header:
        clean_session = session_id.strip() or build_opencode_session_id(
            user_id="default",
            scope="session",
        )
        headers[OPENCODE_SESSION_HEADER] = clean_session

    timeout = httpx2.Timeout(float(settings.timeout_seconds))
    return httpx2.AsyncClient(
        headers=headers,
        timeout=timeout,
        transport=transport,
    )


def build_pydantic_ai_model(
    settings: UserAiSettings,
    *,
    role: AiTaskRole,
    session_id: str,
    http_client: httpx2.AsyncClient | None = None,
) -> Model:
    """Construct a typed PydanticAI ``Model`` after validating URL, API key, and model policy."""
    preset = get_provider_preset(settings.provider)
    try:
        model_name = resolve_model_for_role(settings, role)
    except ValueError as exc:
        raise AiConfigurationError(str(exc)) from exc

    effective_base_url = resolve_effective_base_url(settings)
    if not effective_base_url:
        msg = (
            f"Debés configurar una URL base válida para el proveedor '{preset.label}' "
            "(por ejemplo, http://localhost:11434/v1)."
        )
        raise AiConfigurationError(msg)

    raw_api_key = settings.api_key.strip()
    if raw_api_key:
        effective_api_key = raw_api_key
    elif is_local_base_url(effective_base_url):
        effective_api_key = LOCAL_NO_KEY_PLACEHOLDER
    else:
        msg = (
            f"Falta configurar la clave API para el proveedor remoto '{preset.label}'. "
            "Ingresá una clave API válida o usá un endpoint local."
        )
        raise AiConfigurationError(msg)

    client = (
        http_client
        if http_client is not None
        else build_provider_http_client(settings, session_id=session_id)
    )

    if preset.protocol == "openai":
        openai_provider = OpenAIProvider(
            base_url=effective_base_url,
            api_key=effective_api_key,
            http_client=client,
        )
        profile = (
            OpenAIModelProfile(
                supports_thinking=True,
                openai_chat_thinking_field="reasoning_content",
            )
            if settings.provider == "opencode_go_openai"
            else None
        )
        return OpenAIChatModel(model_name, provider=openai_provider, profile=profile)

    anthropic_provider = AnthropicProvider(
        base_url=effective_base_url,
        api_key=effective_api_key,
        http_client=client,
    )
    return AnthropicModel(model_name, provider=anthropic_provider)
