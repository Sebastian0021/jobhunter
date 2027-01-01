"""Offline unit tests for dynamic provider model catalog fetching and fallbacks."""

from __future__ import annotations

import json

import httpx2

from app.backend.ai.catalog import OPENCODE_GO_MODELS_URL, list_provider_models
from app.backend.ai.config import UserAiSettings


def _opencode_payload() -> dict[str, object]:
    return {
        "object": "list",
        "data": [
            {
                "id": "glm-5.4",
                "name": "GLM-5.4",
                "type": "chat",
                "api": {
                    "chat-completions": {"base_url": "https://opencode.ai/inference/go/openai/v1"}
                },
                "go": {"featured": False},
            },
            {
                "id": "glm-5.3",
                "name": "GLM-5.3",
                "type": "chat",
                "description": "Flagship GLM model",
                "api": {
                    "chat-completions": {"base_url": "https://opencode.ai/inference/go/openai/v1"}
                },
                "go": {"featured": True},
            },
            {
                "id": "deepseek-v4.1-flash-fast",
                "name": "DeepSeek V4.1 Flash Fast",
                "type": "chat",
                "api": {
                    "chat-completions": {"base_url": "https://opencode.ai/inference/go/openai/v1"}
                },
                "go": {"featured": True},
            },
            {
                "id": "claude-haiku-5-5",
                "name": "Claude Haiku 5.5",
                "type": "chat",
                "api": {"messages": {"base_url": "https://opencode.ai/inference/go/anthropic/v1"}},
                "go": {"featured": True},
            },
            {
                "id": "qwen3.8-max",
                "name": "Qwen3.8 Max",
                "type": "chat",
                "api": {"messages": {"base_url": "https://opencode.ai/inference/go/anthropic/v1"}},
                "go": {"featured": False},
            },
            {
                "id": "minimax-m4",
                "name": "MiniMax M4",
                "type": "chat",
                "api": {
                    "chat-completions": {"base_url": "https://opencode.ai/inference/go/openai/v1"},
                    "messages": {"base_url": "https://opencode.ai/inference/go/anthropic/v1"},
                },
                "go": {"featured": False},
            },
            {
                "id": "text-embedding-3-small",
                "name": "text-embedding-3-small",
                "type": "embedding",
                "api": {"embeddings": {"base_url": "https://opencode.ai/inference/go/openai/v1"}},
                "go": {"featured": False},
            },
            {
                "id": "jev-1.16",
                "name": "Jev 1.16",
                "type": "systemone",
                "api": {"systemone": {"base_url": "https://opencode.ai/inference/go/systemone/v1"}},
                "go": {"featured": False},
            },
        ],
    }


def test_opencode_go_openai_filters_chat_completions_excludes_fast_and_sorts_featured() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen_urls.append(str(request.url))
        return httpx2.Response(200, json=_opencode_payload())

    transport = httpx2.MockTransport(handler)

    openai_resp = list_provider_models(
        UserAiSettings(provider="opencode_go_openai"),
        transport=transport,
    )
    assert seen_urls[0] == OPENCODE_GO_MODELS_URL
    assert openai_resp.source == "live"
    assert openai_resp.provider == "opencode_go_openai"
    assert openai_resp.warning == ""
    assert [m.id for m in openai_resp.models] == ["glm-5.3", "glm-5.4", "minimax-m4"]
    assert openai_resp.models[0].featured is True

    anthropic_resp = list_provider_models(
        UserAiSettings(provider="opencode_go_anthropic"),
        transport=transport,
    )
    assert seen_urls[1] == OPENCODE_GO_MODELS_URL
    assert anthropic_resp.source == "live"
    assert anthropic_resp.provider == "opencode_go_anthropic"
    assert [m.id for m in anthropic_resp.models] == [
        "claude-haiku-5-5",
        "minimax-m4",
        "qwen3.8-max",
    ]
    assert anthropic_resp.models[0].featured is True


def test_openai_compatible_and_anthropic_catalog_fetch_and_auth_headers() -> None:
    captured: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append((str(request.url), dict(request.headers)))
        if "api.anthropic.com" in str(request.url):
            return httpx2.Response(
                200,
                json={
                    "data": [
                        {"id": "claude-sonnet-4-5", "display_name": "Claude Sonnet 4.5"},
                        {"id": "claude-fast-preview", "display_name": "Claude Fast"},
                    ]
                },
            )
        return httpx2.Response(
            200,
            json={
                "data": [
                    {"id": "qwen2.5:14b"},
                    {"id": "nomic-embed-text-embedding"},
                    {"id": "llama-fast"},
                ]
            },
        )

    transport = httpx2.MockTransport(handler)

    # Empty base_url for openai_compatible returns fallback warning without network call
    empty_resp = list_provider_models(
        UserAiSettings(provider="openai_compatible", base_url=""),
        transport=transport,
    )
    assert empty_resp.source == "fallback"
    assert empty_resp.models == []
    assert "URL base" in empty_resp.warning
    assert captured == []

    # Remote openai_compatible sends Bearer auth
    remote_resp = list_provider_models(
        UserAiSettings(
            provider="openai_compatible",
            base_url="https://api.example.test/v1/",
            api_key="sk-custom-12345",
        ),
        transport=transport,
    )
    assert remote_resp.source == "live"
    assert [m.id for m in remote_resp.models] == ["qwen2.5:14b"]
    assert captured[0][0] == "https://api.example.test/v1/models"
    assert captured[0][1].get("authorization") == "Bearer sk-custom-12345"

    # Local Ollama without key omits Authorization header
    local_resp = list_provider_models(
        UserAiSettings(
            provider="openai_compatible",
            base_url="http://localhost:11434/v1",
            api_key="",
        ),
        transport=transport,
    )
    assert local_resp.source == "live"
    assert [m.id for m in local_resp.models] == ["qwen2.5:14b"]
    assert captured[1][0] == "http://localhost:11434/v1/models"
    assert "authorization" not in captured[1][1]

    # Anthropic without key uses fallback suggestions without calling network
    anth_no_key = list_provider_models(
        UserAiSettings(provider="anthropic", api_key=""),
        transport=transport,
    )
    assert anth_no_key.source == "fallback"
    assert len(anth_no_key.models) >= 1
    assert "API key" in anth_no_key.warning

    # Anthropic with key sends x-api-key and anthropic-version
    anth_resp = list_provider_models(
        UserAiSettings(provider="anthropic", api_key="sk-ant-99999"),
        transport=transport,
    )
    assert anth_resp.source == "live"
    assert [m.id for m in anth_resp.models] == ["claude-sonnet-4-5"]
    assert captured[2][0] == "https://api.anthropic.com/v1/models"
    assert captured[2][1].get("x-api-key") == "sk-ant-99999"
    assert captured[2][1].get("anthropic-version") == "2023-06-01"


def test_catalog_falls_back_gracefully_and_scrubs_api_key_on_error() -> None:
    secret = "sk-secret-catalog-leak-4321"

    def failing_handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            401,
            content=json.dumps({"error": f"Invalid key {secret}"}).encode("utf-8"),
        )

    transport = httpx2.MockTransport(failing_handler)
    resp = list_provider_models(
        UserAiSettings(provider="opencode_go_openai", api_key=secret),
        transport=transport,
    )
    assert resp.source == "fallback"
    assert len(resp.models) >= 3
    assert any(m.id == "glm-5.3" for m in resp.models)
    assert secret not in resp.model_dump_json()
    assert resp.warning != ""

    def raising_handler(_request: httpx2.Request) -> httpx2.Response:
        msg = f"Network error using {secret}"
        raise httpx2.ConnectError(msg)

    resp_exc = list_provider_models(
        UserAiSettings(provider="opencode_go_anthropic", api_key=secret),
        transport=httpx2.MockTransport(raising_handler),
    )
    assert resp_exc.source == "fallback"
    assert len(resp_exc.models) >= 2
    assert secret not in resp_exc.model_dump_json()
    assert "[REDACTED]" in resp_exc.warning
