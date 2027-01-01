"""Dynamic model catalog fetcher for OpenCode Go, OpenAI-compatible, and Anthropic."""

from __future__ import annotations

from typing import Any

import httpx2

from app.backend.ai.config import (
    AiModelOptionView,
    AiModelsListResponse,
    AiProviderKind,
    UserAiSettings,
    get_provider_preset,
    is_local_base_url,
    resolve_effective_base_url,
    sanitize_error_message,
)
from app.backend.ai.native_client import _run_coro
from app.shared.contracts import FORBIDDEN_FAST_MODEL_RE

OPENCODE_GO_MODELS_URL = "https://opencode.ai/inference/go/v1/models"
_ANTHROPIC_VERSION = "2023-06-01"

_FALLBACK_MODELS: dict[AiProviderKind, tuple[AiModelOptionView, ...]] = {
    "opencode_go_openai": (
        AiModelOptionView(id="glm-5.3", label="GLM-5.3", featured=True),
        AiModelOptionView(id="kimi-k3.1-pro", label="Kimi K3.1 Pro", featured=True),
        AiModelOptionView(id="deepseek-v4.1-flash", label="DeepSeek V4.1 Flash", featured=True),
        AiModelOptionView(id="kimi-k3.2-flash", label="Kimi K3.2 Flash", featured=True),
        AiModelOptionView(id="step-5", label="Step 5", featured=True),
        AiModelOptionView(id="glm-5.4", label="GLM-5.4"),
        AiModelOptionView(id="minimax-m4", label="MiniMax M4"),
        AiModelOptionView(id="deepseek-v4-pro", label="DeepSeek V4 Pro"),
        AiModelOptionView(id="kimi-k3", label="Kimi K3"),
    ),
    "opencode_go_anthropic": (
        AiModelOptionView(id="claude-haiku-5-5", label="Claude Haiku 5.5", featured=True),
        AiModelOptionView(id="minimax-m4", label="MiniMax M4"),
        AiModelOptionView(id="minimax-m3", label="MiniMax M3"),
        AiModelOptionView(id="qwen4-max", label="Qwen4 Max"),
        AiModelOptionView(id="qwen3.8-max", label="Qwen3.8 Max"),
        AiModelOptionView(id="qwen3.8-flash", label="Qwen3.8 Flash"),
    ),
    "anthropic": (
        AiModelOptionView(id="claude-sonnet-4-5", label="Claude Sonnet 4.5", featured=True),
        AiModelOptionView(id="claude-haiku-4-5", label="Claude Haiku 4.5"),
        AiModelOptionView(id="claude-opus-4-1", label="Claude Opus 4.1"),
    ),
    "openai_compatible": (),
}


def _fallback_response(provider: AiProviderKind, warning: str = "") -> AiModelsListResponse:
    return AiModelsListResponse(
        provider=provider,
        models=list(_FALLBACK_MODELS[provider]),
        source="fallback",
        warning=warning,
    )


def _resolve_models_request(settings: UserAiSettings) -> tuple[str, dict[str, str]] | str:
    """Return ``(url, headers)`` or a Spanish warning message if remote call should be skipped."""
    preset = get_provider_preset(settings.provider)
    raw_base = settings.base_url.strip()
    effective_base = resolve_effective_base_url(settings).rstrip("/")
    api_key = settings.api_key.strip()

    if settings.provider in {"opencode_go_openai", "opencode_go_anthropic"}:
        if not raw_base or raw_base.rstrip("/") == preset.default_base_url.rstrip("/"):
            return OPENCODE_GO_MODELS_URL, {}
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        return f"{effective_base}/models", headers

    if settings.provider == "openai_compatible":
        if not effective_base:
            return "Ingresá una URL base para consultar los modelos disponibles."
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        return f"{effective_base}/models", headers

    # Direct Anthropic API
    if not api_key and not is_local_base_url(effective_base):
        return (
            "Ingresá tu API key de Anthropic para consultar la lista en vivo; "
            "se muestran modelos sugeridos."
        )
    models_url = (
        f"{effective_base}/models"
        if effective_base.endswith("/v1")
        else f"{effective_base}/v1/models"
    )
    headers = {"anthropic-version": _ANTHROPIC_VERSION}
    if api_key:
        headers["x-api-key"] = api_key
    return models_url, headers


def _extract_models(payload: Any, provider: AiProviderKind) -> list[AiModelOptionView]:
    if not isinstance(payload, dict):
        return []
    raw_items = payload.get("data")
    if not isinstance(raw_items, list):
        return []

    required_api = (
        "chat-completions"
        if provider == "opencode_go_openai"
        else "messages"
        if provider == "opencode_go_anthropic"
        else None
    )
    is_opencode = provider in {"opencode_go_openai", "opencode_go_anthropic"}

    seen: set[str] = set()
    options: list[AiModelOptionView] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id or model_id in seen:
            continue
        if FORBIDDEN_FAST_MODEL_RE.search(model_id):
            continue
        if "embedding" in model_id.lower():
            continue

        model_type = item.get("type")
        if is_opencode and model_type is not None and str(model_type) != "chat":
            continue

        api_info = item.get("api")
        if required_api is not None and isinstance(api_info, dict) and required_api not in api_info:
            continue

        go_meta = item.get("go")
        featured = bool(go_meta.get("featured")) if isinstance(go_meta, dict) else False
        label = str(item.get("name") or item.get("display_name") or model_id).strip() or model_id
        description = str(item.get("description") or "").strip()
        seen.add(model_id)
        options.append(
            AiModelOptionView(
                id=model_id,
                label=label,
                featured=featured,
                description=description,
            )
        )

    options.sort(key=lambda opt: (not opt.featured, opt.label.lower()))
    return options


async def _fetch_models_async(
    settings: UserAiSettings,
    *,
    url: str,
    headers: dict[str, str],
    transport: httpx2.AsyncBaseTransport | None,
    timeout_seconds: float,
) -> AiModelsListResponse:
    timeout = httpx2.Timeout(min(float(settings.timeout_seconds), timeout_seconds))
    async with httpx2.AsyncClient(timeout=timeout, transport=transport) as client:
        response = await client.get(url, headers=headers)
        if response.status_code >= 400:
            body_preview = response.text.strip()[:240]
            msg = f"HTTP {response.status_code} al consultar modelos: {body_preview}"
            raise RuntimeError(msg)
        payload = response.json()

    models = _extract_models(payload, settings.provider)
    if not models:
        return _fallback_response(
            settings.provider,
            warning=(
                "El proveedor no devolvió modelos de chat compatibles; se usa la lista sugerida."
            ),
        )
    return AiModelsListResponse(
        provider=settings.provider,
        models=models,
        source="live",
    )


def list_provider_models(
    settings: UserAiSettings,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    timeout_seconds: float = 12.0,
) -> AiModelsListResponse:
    """Fetch available non-Fast chat models for a provider with sanitized fallback."""
    resolved = _resolve_models_request(settings)
    if isinstance(resolved, str):
        return _fallback_response(settings.provider, warning=resolved)

    url, headers = resolved
    try:
        return _run_coro(
            _fetch_models_async(
                settings,
                url=url,
                headers=headers,
                transport=transport,
                timeout_seconds=timeout_seconds,
            )
        )
    except Exception as exc:
        safe_detail = sanitize_error_message(str(exc), settings.api_key)
        warning = (
            "No se pudo actualizar el catálogo en vivo; se muestran modelos sugeridos. "
            f"Detalle: {safe_detail}"
        )
        return _fallback_response(settings.provider, warning=warning)
