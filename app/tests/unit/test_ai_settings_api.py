"""Offline API tests for /api/users/{user_id}/ai-settings endpoints."""

from __future__ import annotations

import stat
from pathlib import Path

from fastapi.testclient import TestClient

from app.backend.ai.config import AiConnectionTestResult, UserAiSettings
from app.backend.api.main import create_app
from app.tests.api_env import build_api_test_env


def test_get_put_ai_settings_api_masks_and_preserves_key_and_rejects_422(
    tmp_path: Path,
) -> None:
    env = build_api_test_env(tmp_path, with_profiles=True)
    # Use hermes provider so active_engine reflects native vs hermes clearly.
    env_hermes = env.model_copy(update={"llm_provider": "hermes"})
    client = TestClient(create_app(env_hermes))

    # Default GET when ai_settings.yaml does not exist yet
    res_get = client.get("/api/users/default/ai-settings")
    assert res_get.status_code == 200
    body = res_get.json()
    assert body["enabled"] is False
    assert body["provider"] == "opencode_go_openai"
    assert body["has_api_key"] is False
    assert body["api_key_masked"] == ""
    assert body["active_engine"] == "hermes"
    assert body["requires_session_header"] is True
    assert len(body["provider_presets"]) == 4

    # Save with API key
    secret = "sk-live-opencode-test-key-7788"
    res_put = client.put(
        "/api/users/default/ai-settings",
        json={
            "enabled": True,
            "provider": "opencode_go_openai",
            "base_url": "",
            "api_key": secret,
            "clear_api_key": False,
            "default_model": "glm-5",
            "scoring_model": "kimi-k3",
            "tailoring_model": "",
            "chat_model": "",
            "timeout_seconds": 120,
        },
    )
    assert res_put.status_code == 200
    put_body = res_put.json()
    assert put_body["enabled"] is True
    assert put_body["has_api_key"] is True
    assert put_body["api_key_masked"].endswith("7788")
    assert put_body["active_engine"] == "native"
    assert secret not in res_put.text

    settings_file = env_hermes.jobhunter_data_dir / "users" / "default" / "ai_settings.yaml"
    assert settings_file.is_file()
    assert stat.S_IMODE(settings_file.stat().st_mode) == 0o600

    # Update model omitting api_key -> stored key is preserved
    res_update = client.put(
        "/api/users/default/ai-settings",
        json={
            "enabled": True,
            "provider": "opencode_go_openai",
            "base_url": "",
            "api_key": None,
            "clear_api_key": False,
            "default_model": "kimi-k3",
            "scoring_model": "",
            "tailoring_model": "",
            "chat_model": "",
            "timeout_seconds": 90,
        },
    )
    assert res_update.status_code == 200
    assert res_update.json()["has_api_key"] is True
    assert res_update.json()["api_key_masked"].endswith("7788")
    assert res_update.json()["default_model"] == "kimi-k3"

    # Rejects Fast model and invalid base_url with 422 without corrupting saved file
    res_fast = client.put(
        "/api/users/default/ai-settings",
        json={
            "enabled": True,
            "provider": "opencode_go_openai",
            "base_url": "",
            "default_model": "gemini-fast",
        },
    )
    assert res_fast.status_code == 422

    res_bad_url = client.put(
        "/api/users/default/ai-settings",
        json={
            "enabled": True,
            "provider": "openai_compatible",
            "base_url": "file:///etc/passwd",
            "default_model": "llama3",
        },
    )
    assert res_bad_url.status_code == 422

    res_after_errors = client.get("/api/users/default/ai-settings")
    assert res_after_errors.status_code == 200
    assert res_after_errors.json()["default_model"] == "kimi-k3"
    assert res_after_errors.json()["has_api_key"] is True

    # Clear API key explicitly
    res_clear = client.put(
        "/api/users/default/ai-settings",
        json={
            "enabled": True,
            "provider": "opencode_go_openai",
            "base_url": "",
            "clear_api_key": True,
            "default_model": "kimi-k3",
        },
    )
    assert res_clear.status_code == 200
    assert res_clear.json()["has_api_key"] is False
    assert res_clear.json()["api_key_masked"] == ""
    assert res_clear.json()["active_engine"] == "hermes"


def test_post_test_connection_uses_injected_tester_and_scrubs_secret_on_error(
    tmp_path: Path,
) -> None:
    env = build_api_test_env(tmp_path, with_profiles=True)
    secret = "sk-super-secret-leak-check-9999"
    captured: list[tuple[UserAiSettings, str]] = []

    def ok_tester(settings: UserAiSettings, user_id: str) -> AiConnectionTestResult:
        captured.append((settings, user_id))
        return AiConnectionTestResult(
            ok=True,
            provider=settings.provider,
            model_used=settings.default_model,
            effective_base_url="https://opencode.ai/inference/go/openai/v1",
            latency_ms=42,
            reply_preview="OK",
        )

    client_ok = TestClient(create_app(env, ai_connection_tester=ok_tester))
    # Persist a key first so test without api_key override reuses it
    client_ok.put(
        "/api/users/default/ai-settings",
        json={
            "enabled": True,
            "provider": "opencode_go_openai",
            "api_key": secret,
            "default_model": "glm-5",
        },
    )

    res_ok = client_ok.post(
        "/api/users/default/ai-settings/test",
        json={"default_model": "kimi-k3"},
    )
    assert res_ok.status_code == 200
    assert res_ok.json()["ok"] is True
    assert res_ok.json()["latency_ms"] == 42
    assert res_ok.json()["model_used"] == "kimi-k3"
    assert len(captured) == 1
    assert captured[0][0].api_key == secret
    assert captured[0][1] == "default"

    # Raising tester leaking api_key in exception message must be scrubbed
    def leaking_tester(settings: UserAiSettings, _user_id: str) -> AiConnectionTestResult:
        msg = f"401 Unauthorized for key {settings.api_key}"
        raise RuntimeError(msg)

    client_err = TestClient(create_app(env, ai_connection_tester=leaking_tester))
    res_err = client_err.post("/api/users/default/ai-settings/test", json={})
    assert res_err.status_code == 200
    err_body = res_err.json()
    assert err_body["ok"] is False
    assert secret not in res_err.text
    assert "[REDACTED]" in err_body["error_detail"]


def test_post_ai_models_uses_injected_fetcher_and_preserves_stored_key(
    tmp_path: Path,
) -> None:
    from app.backend.ai.config import AiModelOptionView, AiModelsListResponse

    env = build_api_test_env(tmp_path, with_profiles=True)
    secret = "sk-models-route-secret-8888"
    captured: list[UserAiSettings] = []

    def fake_fetcher(settings: UserAiSettings) -> AiModelsListResponse:
        captured.append(settings)
        return AiModelsListResponse(
            provider=settings.provider,
            models=[
                AiModelOptionView(id="glm-5.3", label="GLM-5.3", featured=True),
                AiModelOptionView(id="kimi-k3.1-pro", label="Kimi K3.1 Pro", featured=True),
            ],
            source="live",
            warning=f"Aviso con {settings.api_key}" if settings.api_key else "",
        )

    client = TestClient(create_app(env, ai_models_fetcher=fake_fetcher))
    client.put(
        "/api/users/default/ai-settings",
        json={
            "enabled": True,
            "provider": "opencode_go_openai",
            "api_key": secret,
            "default_model": "glm-5.3",
        },
    )

    resp = client.post(
        "/api/users/default/ai-settings/models",
        json={"provider": "opencode_go_openai"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["source"] == "live"
    assert [m["id"] for m in body["models"]] == ["glm-5.3", "kimi-k3.1-pro"]
    assert len(captured) == 1
    assert captured[0].api_key == secret
    assert secret not in resp.text
    assert "[REDACTED]" in body["warning"]

    assert client.post("/api/users/no-such-user/ai-settings/models", json={}).status_code == 404
    assert (
        client.post(
            "/api/users/default/ai-settings/models",
            json={"base_url": "file:///etc/passwd"},
        ).status_code
        == 422
    )


def test_unknown_user_returns_404(tmp_path: Path) -> None:
    env = build_api_test_env(tmp_path, with_profiles=True)
    client = TestClient(create_app(env))

    assert client.get("/api/users/no-such-user/ai-settings").status_code == 404
    assert (
        client.put(
            "/api/users/no-such-user/ai-settings",
            json={
                "enabled": False,
                "provider": "opencode_go_openai",
                "default_model": "glm-5",
            },
        ).status_code
        == 404
    )
    assert client.post("/api/users/no-such-user/ai-settings/test", json={}).status_code == 404
