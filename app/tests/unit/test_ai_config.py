"""Offline unit tests for per-user AI settings YAML persistence (0o600) and validators."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.backend.ai.config import (
    AI_PROVIDER_PRESETS,
    AiSettingsUpdateRequest,
    UserAiSettings,
    apply_ai_settings_update,
    is_local_base_url,
    load_user_ai_settings,
    mask_api_key,
    resolve_effective_base_url,
    resolve_model_for_role,
    sanitize_error_message,
    save_user_ai_settings,
    to_public_ai_settings_view,
)
from app.shared.config import EnvSettings
from app.shared.contracts import ModelTaskRole


def _make_env(tmp_path: Path, *, llm_provider: str = "hermes") -> EnvSettings:
    data_dir = tmp_path / "data"
    return EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=data_dir / "config.yaml",
        JOBHUNTER_DB_PATH=data_dir / "jobs.sqlite",
        LLM_PROVIDER=llm_provider,  # type: ignore[arg-type]
    )


def test_load_default_ai_settings_when_file_missing(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    loaded = load_user_ai_settings(env, "demo-user")

    assert loaded == UserAiSettings()
    assert loaded.schema_version == 1
    assert loaded.enabled is False
    assert loaded.provider == "opencode_go_openai"
    assert loaded.api_key == ""
    assert loaded.default_model == "glm-5.3"
    assert resolve_effective_base_url(loaded) == "https://opencode.ai/inference/go/openai/v1"
    preset_ids = [preset.id for preset in AI_PROVIDER_PRESETS]
    assert preset_ids == [
        "opencode_go_openai",
        "opencode_go_anthropic",
        "openai_compatible",
        "anthropic",
    ]


def test_save_and_load_ai_settings_enforces_0600_and_masks_key(tmp_path: Path) -> None:
    env = _make_env(tmp_path, llm_provider="hermes")
    secret = "sk-opencode-super-secret-value-9a2f"
    settings = UserAiSettings(
        enabled=True,
        provider="opencode_go_openai",
        api_key=secret,
        default_model="glm-5",
        scoring_model="kimi-k3",
        timeout_seconds=90,
    )

    saved_path = save_user_ai_settings(env, "alice", settings)
    assert saved_path == env.jobhunter_data_dir / "users" / "alice" / "ai_settings.yaml"
    assert stat.S_IMODE(saved_path.stat().st_mode) == 0o600

    reloaded = load_user_ai_settings(env, "alice")
    assert reloaded == settings

    public_view = to_public_ai_settings_view(reloaded, env=env)
    assert public_view.has_api_key is True
    assert public_view.api_key_masked.endswith("9a2f")
    assert "••••" in public_view.api_key_masked
    assert secret not in public_view.model_dump_json()
    assert public_view.requires_session_header is True
    assert public_view.active_engine == "native"

    assert mask_api_key("") == ""
    assert mask_api_key("short") == "••••"
    assert secret not in mask_api_key(secret)
    assert secret not in sanitize_error_message(f"401 Unauthorized using {secret}", secret)
    assert "[REDACTED]" in sanitize_error_message(f"401 Unauthorized using {secret}", secret)

    assert resolve_model_for_role(reloaded, ModelTaskRole.SCORING) == "kimi-k3"
    assert resolve_model_for_role(reloaded, ModelTaskRole.TAILORING) == "glm-5"
    assert resolve_model_for_role(reloaded, "chat") == "glm-5"


def test_update_preserves_existing_api_key_when_omitted_and_clears_when_requested() -> None:
    existing = UserAiSettings(
        enabled=True,
        provider="opencode_go_openai",
        api_key="sk-existing-key-1234",
        default_model="glm-5",
    )

    # Omitting api_key (None) preserves the stored key
    updated_none = apply_ai_settings_update(
        existing,
        AiSettingsUpdateRequest(
            enabled=True,
            provider="opencode_go_anthropic",
            default_model="claude-sonnet-4",
            api_key=None,
            clear_api_key=False,
        ),
    )
    assert updated_none.api_key == "sk-existing-key-1234"
    assert updated_none.provider == "opencode_go_anthropic"
    assert updated_none.default_model == "claude-sonnet-4"

    # Empty string without clear_api_key also preserves the stored key
    updated_blank = apply_ai_settings_update(
        existing,
        AiSettingsUpdateRequest(
            enabled=False,
            provider="opencode_go_openai",
            default_model="glm-5",
            api_key="   ",
            clear_api_key=False,
        ),
    )
    assert updated_blank.api_key == "sk-existing-key-1234"
    assert updated_blank.enabled is False

    # Replacing with a non-empty key updates it
    updated_new = apply_ai_settings_update(
        existing,
        AiSettingsUpdateRequest(
            enabled=True,
            provider="opencode_go_openai",
            default_model="glm-5",
            api_key="sk-new-key-5678",
        ),
    )
    assert updated_new.api_key == "sk-new-key-5678"

    # Explicit clear removes it
    cleared = apply_ai_settings_update(
        existing,
        AiSettingsUpdateRequest(
            enabled=True,
            provider="opencode_go_openai",
            default_model="glm-5",
            clear_api_key=True,
        ),
    )
    assert cleared.api_key == ""


def test_rejects_fast_models_and_invalid_base_url() -> None:
    with pytest.raises(ValidationError, match="Fast"):
        UserAiSettings(default_model="gemini-fast")

    with pytest.raises(ValidationError, match="Fast"):
        UserAiSettings(scoring_model="opencode-go:glm-fast")

    with pytest.raises(ValidationError, match="Fast"):
        UserAiSettings(tailoring_model="fast-model")

    with pytest.raises(ValidationError, match="Fast"):
        UserAiSettings(chat_model="claude/fast")

    with pytest.raises(ValidationError, match="http"):
        UserAiSettings(base_url="file:///etc/passwd")

    with pytest.raises(ValidationError, match="http"):
        UserAiSettings(base_url="ftp://example.com/v1")

    with pytest.raises(ValidationError, match="http"):
        UserAiSettings(base_url="https://")

    with pytest.raises(ValidationError):
        UserAiSettings(default_model="   ")

    with pytest.raises(ValidationError):
        UserAiSettings(timeout_seconds=5)

    with pytest.raises(ValidationError):
        UserAiSettings(timeout_seconds=600)


def test_local_ollama_base_url_detection(tmp_path: Path) -> None:
    assert is_local_base_url("http://localhost:11434/v1") is True
    assert is_local_base_url("http://127.0.0.1:11434/v1") is True
    assert is_local_base_url("http://[::1]:11434/v1") is True
    assert is_local_base_url("https://opencode.ai/inference/go/openai/v1") is False
    assert is_local_base_url("https://api.openai.com/v1") is False
    assert is_local_base_url("") is False

    env_hermes = _make_env(tmp_path, llm_provider="hermes")
    ollama_settings = UserAiSettings(
        enabled=True,
        provider="openai_compatible",
        base_url="http://localhost:11434/v1",
        api_key="",
        default_model="qwen2.5:14b",
    )
    assert to_public_ai_settings_view(ollama_settings, env=env_hermes).active_engine == "native"

    remote_no_key = UserAiSettings(
        enabled=True,
        provider="opencode_go_openai",
        api_key="",
        default_model="glm-5",
    )
    assert to_public_ai_settings_view(remote_no_key, env=env_hermes).active_engine == "hermes"

    env_mock = _make_env(tmp_path, llm_provider="mock")
    assert to_public_ai_settings_view(ollama_settings, env=env_mock).active_engine == "mock"
