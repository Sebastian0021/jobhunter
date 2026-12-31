"""Offline deterministic unit tests for native PydanticAI provider, client, and resolver."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from app.backend.ai import (
    AiConfigurationError,
    AiExecutionError,
    NativeLlmClient,
    UserAiSettings,
    build_opencode_session_id,
    build_provider_http_client,
    build_pydantic_ai_model,
    resolve_llm_client,
    run_ai_connection_test,
    save_user_ai_settings,
)
from app.backend.ingestors.base import compute_dedup_hash
from app.backend.llm.hermes_client import HermesClient, UtcExclusionWindowError
from app.shared.config import EnvSettings, RuntimeBundle, load_master_facts, load_tracks
from app.shared.contracts import (
    AppYamlConfig,
    AtsScoreOutput,
    JobOffer,
    ModelTaskRole,
    SchedulerConfig,
    ScoreGrade,
    TailoredCvDraft,
    UserProfile,
    UtcExclusionWindow,
)

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


def _sample_offer() -> JobOffer:
    url = "https://example.invalid/jobs/42"
    return JobOffer(
        source_id="test_source",
        external_id="offer-42",
        dedup_hash=compute_dedup_hash("Acme Corp", "Senior Python Backend Engineer", "Remote", url),
        title="Senior Python Backend Engineer",
        company="Acme Corp",
        url=url,
        location="Remote",
        description_raw="Looking for Python, FastAPI, PostgreSQL and Docker experience.",
        raw_payload={"secret_raw": "never-forward-this"},
    )


def _load_fixture_facts_and_track() -> tuple[Any, Any]:
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    track = next(iter(tracks.values()))
    return facts, track


def _make_runtime_bundle(
    tmp_path: Path,
    *,
    llm_provider: str = "hermes",
    user_id: str = "alice",
) -> RuntimeBundle:
    data_dir = tmp_path / "data"
    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=data_dir / "config.yaml",
        JOBHUNTER_DB_PATH=data_dir / "jobs.sqlite",
        LLM_PROVIDER=llm_provider,  # type: ignore[arg-type]
    )
    facts, _ = _load_fixture_facts_and_track()
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    return RuntimeBundle(
        env=env,
        config=AppYamlConfig(),
        master_facts=facts,
        tracks=tracks,
        user=UserProfile(user_id=user_id, display_name="Alice"),
    )


def test_opencode_go_openai_and_anthropic_inject_session_header() -> None:
    sid_first = build_opencode_session_id(user_id="alice", scope="scoring")
    sid_second = build_opencode_session_id(user_id="alice", scope="scoring")
    assert sid_first == sid_second
    assert sid_first.startswith("jh-")
    assert "alice" in sid_first

    seen_openai_headers: list[dict[str, str]] = []
    seen_anthropic_headers: list[dict[str, str]] = []

    def openai_handler(request: httpx2.Request) -> httpx2.Response:
        seen_openai_headers.append(dict(request.headers))
        return httpx2.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 1700000000,
                "model": "glm-5",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "OK"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
            },
        )

    def anthropic_handler(request: httpx2.Request) -> httpx2.Response:
        seen_anthropic_headers.append(dict(request.headers))
        return httpx2.Response(
            200,
            json={
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4",
                "content": [{"type": "text", "text": "OK"}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 5, "output_tokens": 1},
            },
        )

    async def _run_both() -> tuple[str, str]:
        openai_settings = UserAiSettings(
            enabled=True,
            provider="opencode_go_openai",
            api_key="sk-opencode-openai-test",
            default_model="glm-5",
        )
        async with build_provider_http_client(
            openai_settings,
            session_id=sid_first,
            transport=httpx2.MockTransport(openai_handler),
        ) as openai_http:
            openai_model = build_pydantic_ai_model(
                openai_settings,
                role=ModelTaskRole.SCORING,
                session_id=sid_first,
                http_client=openai_http,
            )
            openai_result = await Agent(openai_model, output_type=str).run("Responde OK")

        anthropic_settings = UserAiSettings(
            enabled=True,
            provider="opencode_go_anthropic",
            api_key="sk-opencode-anthropic-test",
            default_model="claude-sonnet-4",
        )
        async with build_provider_http_client(
            anthropic_settings,
            session_id=sid_first,
            transport=httpx2.MockTransport(anthropic_handler),
        ) as anthropic_http:
            anthropic_model = build_pydantic_ai_model(
                anthropic_settings,
                role=ModelTaskRole.TAILORING,
                session_id=sid_first,
                http_client=anthropic_http,
            )
            anthropic_result = await Agent(anthropic_model, output_type=str).run("Responde OK")

        return str(openai_result.output), str(anthropic_result.output)

    openai_out, anthropic_out = asyncio.run(_run_both())
    assert openai_out == "OK"
    assert anthropic_out == "OK"
    assert len(seen_openai_headers) == 1
    assert len(seen_anthropic_headers) == 1
    assert seen_openai_headers[0].get("x-opencode-session") == sid_first
    assert seen_anthropic_headers[0].get("x-opencode-session") == sid_first


def test_remote_provider_without_api_key_raises_spanish_config_error() -> None:
    for provider in ("opencode_go_openai", "opencode_go_anthropic", "anthropic"):
        remote_settings = UserAiSettings(
            enabled=True,
            provider=provider,  # type: ignore[arg-type]
            api_key="",
            default_model="glm-5",
        )
        with pytest.raises(AiConfigurationError, match="clave API"):
            build_pydantic_ai_model(
                remote_settings,
                role=ModelTaskRole.SCORING,
                session_id="jh-alice-scoring",
            )

    missing_url_settings = UserAiSettings(
        enabled=True,
        provider="openai_compatible",
        base_url="",
        api_key="sk-some-key",
        default_model="qwen2.5:14b",
    )
    with pytest.raises(AiConfigurationError, match="URL base"):
        build_pydantic_ai_model(
            missing_url_settings,
            role=ModelTaskRole.SCORING,
            session_id="jh-alice-scoring",
        )

    # Local loopback endpoint without API key must succeed using placeholder "local-no-key"
    captured_auth: list[str] = []

    def local_handler(request: httpx2.Request) -> httpx2.Response:
        captured_auth.append(request.headers.get("authorization", ""))
        return httpx2.Response(
            200,
            json={
                "id": "chatcmpl-local",
                "object": "chat.completion",
                "created": 1700000000,
                "model": "qwen2.5:14b",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "OK"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
            },
        )

    local_settings = UserAiSettings(
        enabled=True,
        provider="openai_compatible",
        base_url="http://localhost:11434/v1",
        api_key="",
        default_model="qwen2.5:14b",
    )

    async def _run_local() -> str:
        async with build_provider_http_client(
            local_settings,
            session_id="jh-alice-local",
            transport=httpx2.MockTransport(local_handler),
        ) as http_client:
            model = build_pydantic_ai_model(
                local_settings,
                role=ModelTaskRole.SCORING,
                session_id="jh-alice-local",
                http_client=http_client,
            )
            result = await Agent(model, output_type=str).run("ping")
            return str(result.output)

    assert asyncio.run(_run_local()) == "OK"
    assert captured_auth == ["Bearer local-no-key"]


def test_native_client_score_offer_returns_typed_ats_output_without_pii(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CANDIDATE_FULL_NAME", "Secret Candidate Name")
    monkeypatch.setenv("CANDIDATE_EMAIL", "secret.candidate@example.org")
    monkeypatch.setenv("CANDIDATE_PHONE", "+54-11-5555-0000")

    facts, track = _load_fixture_facts_and_track()
    excluded_id = facts.summary_facts[0].evidence_id
    scoped_track = track.model_copy(
        update={
            "cv_settings": track.cv_settings.model_copy(
                update={"excluded_evidence_ids": [excluded_id]}
            )
        }
    )

    captured_prompts: list[str] = []
    captured_instructions: list[str] = []

    def fake_score_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        captured_instructions.append(info.instructions or "")
        for msg in messages:
            for part in msg.parts:
                content = getattr(part, "content", "")
                if isinstance(content, str):
                    captured_prompts.append(content)
        output_tool = info.output_tools[0]
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=output_tool.name,
                    args={
                        "score_grade": "A",
                        "score_numeric": 91.5,
                        "ats_keywords_matched": ["Python", "FastAPI"],
                        "ats_keywords_missing": ["Kubernetes"],
                        "rationale": "Fuerte alineación con evidencia verificada.",
                    },
                )
            ]
        )

    settings = UserAiSettings(
        enabled=True,
        provider="opencode_go_openai",
        api_key="sk-opencode-test",
        default_model="glm-5",
    )
    scheduler = SchedulerConfig(
        excluded_utc_windows=[
            UtcExclusionWindow(days=["mon"], start_utc="01:00", end_utc="04:00"),
        ]
    )
    client = NativeLlmClient(
        settings,
        user_id="alice",
        scheduler=scheduler,
        model_override=FunctionModel(fake_score_fn),
    )

    result = client.score_offer(_sample_offer(), scoped_track, facts)
    assert isinstance(result, AtsScoreOutput)
    assert result.score_grade == ScoreGrade.A
    assert result.score_numeric == 91.5
    assert "Python" in result.ats_keywords_matched

    full_instructions = "\n".join(captured_instructions)
    full_prompt = "\n".join(captured_prompts)
    assert "ats-scorer" in full_instructions
    excluded_statement = facts.summary_facts[0].statement
    assert excluded_statement not in full_prompt
    json_block = full_prompt.split("```json\n", 1)[1].rsplit("\n```", 1)[0]
    parsed_payload = json.loads(json_block)
    prompt_summary_ids = [
        item["evidence_id"] for item in parsed_payload["master_facts"]["summary_facts"]
    ]
    assert excluded_id not in prompt_summary_ids
    assert "never-forward-this" not in full_prompt
    for forbidden_pii in (
        "Secret Candidate Name",
        "secret.candidate@example.org",
        "+54-11-5555-0000",
    ):
        assert forbidden_pii not in full_prompt
        assert forbidden_pii not in full_instructions

    # Quiet UTC window enforcement
    monday_quiet = datetime(2026, 12, 28, 2, 30, tzinfo=UTC)
    with pytest.raises(UtcExclusionWindowError):
        client.score_offer(
            _sample_offer(),
            scoped_track,
            facts,
            respect_exclusion_windows=True,
            now_utc=monday_quiet,
        )


def test_native_client_tailor_cv_returns_typed_draft_respecting_language() -> None:
    facts, track = _load_fixture_facts_and_track()
    captured_prompts: list[str] = []
    captured_instructions: list[str] = []

    def fake_tailor_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        captured_instructions.append(info.instructions or "")
        for msg in messages:
            for part in msg.parts:
                content = getattr(part, "content", "")
                if isinstance(content, str):
                    captured_prompts.append(content)
        output_tool = info.output_tools[0]
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=output_tool.name,
                    args={
                        "track_id": track.track_id,
                        "headline": "Senior Python Backend Engineer",
                        "summary": [
                            {
                                "evidence_id": facts.summary_facts[0].evidence_id,
                                "text": "Backend engineer focused on Python and FastAPI.",
                            }
                        ],
                        "experience": [],
                        "projects": [],
                        "education": [],
                        "skills": [],
                        "certifications": [],
                        "languages": [],
                        "form_answers": {"introduction": "Excited to apply for this role."},
                    },
                )
            ]
        )

    settings = UserAiSettings(
        enabled=True,
        provider="opencode_go_anthropic",
        api_key="sk-opencode-test",
        default_model="claude-sonnet-4",
    )
    client = NativeLlmClient(
        settings,
        user_id="alice",
        model_override=FunctionModel(fake_tailor_fn),
    )

    draft = client.tailor_cv(_sample_offer(), track, facts, target_language="en")
    assert isinstance(draft, TailoredCvDraft)
    assert draft.track_id == track.track_id
    assert draft.headline == "Senior Python Backend Engineer"
    assert "cv-tailor-rendercv" in "\n".join(captured_instructions)

    prompt_text = "\n".join(captured_prompts)
    assert '"target_language": "en"' in prompt_text
    assert json.dumps(track.cv_settings.max_pages) in prompt_text


def test_test_connection_reports_latency_and_scrubs_api_key_on_error() -> None:
    secret = "sk-super-secret-live-token-9988"
    settings = UserAiSettings(
        enabled=True,
        provider="opencode_go_openai",
        api_key=secret,
        default_model="glm-5",
    )

    # OK case via TestModel
    ok_client = NativeLlmClient(
        settings,
        user_id="alice",
        model_override=TestModel(custom_output_text="OK listo"),
    )
    ok_result = ok_client.test_connection()
    assert ok_result.ok is True
    assert ok_result.latency_ms >= 0
    assert ok_result.reply_preview == "OK listo"
    assert ok_result.model_used == "glm-5"
    assert ok_result.error_detail == ""

    # Error case leaking api_key inside exception message -> scrubbed with [REDACTED]
    def failing_fn(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        msg = f"401 Unauthorized for bearer token {secret}"
        raise RuntimeError(msg)

    err_client = NativeLlmClient(
        settings,
        user_id="alice",
        model_override=FunctionModel(failing_fn),
    )
    err_result = err_client.test_connection()
    assert err_result.ok is False
    assert err_result.latency_ms >= 0
    assert secret not in err_result.error_detail
    assert "[REDACTED]" in err_result.error_detail

    # Execution failure in score_offer raises sanitized AiExecutionError
    facts, track = _load_fixture_facts_and_track()
    with pytest.raises(AiExecutionError) as exc_info:
        err_client.score_offer(_sample_offer(), track, facts)
    assert secret not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)

    # Config error in run_ai_connection_test returns ok=False in Spanish without raising
    unconfigured = UserAiSettings(
        enabled=True,
        provider="opencode_go_openai",
        api_key="",
        default_model="glm-5",
    )
    cfg_result = run_ai_connection_test(unconfigured, user_id="alice")
    assert cfg_result.ok is False
    assert "clave API" in cfg_result.error_detail

    # Works safely even when called from inside an active asyncio event loop
    async def _call_inside_loop() -> Any:
        return ok_client.test_connection()

    loop_result = asyncio.run(_call_inside_loop())
    assert loop_result.ok is True
    assert loop_result.reply_preview == "OK listo"


def test_resolve_llm_client_prefers_native_when_enabled_and_respects_mock(
    tmp_path: Path,
) -> None:
    # 1) env.llm_provider == "mock" -> always HermesClient even if native is enabled with key
    bundle_mock = _make_runtime_bundle(tmp_path / "case1", llm_provider="mock")
    save_user_ai_settings(
        bundle_mock.env,
        bundle_mock.user.user_id,
        UserAiSettings(
            enabled=True,
            provider="opencode_go_openai",
            api_key="sk-live-key",
            default_model="glm-5",
        ),
    )
    assert isinstance(resolve_llm_client(bundle_mock), HermesClient)

    # 2) ai_settings.enabled == False -> HermesClient
    bundle_disabled = _make_runtime_bundle(tmp_path / "case2", llm_provider="hermes")
    save_user_ai_settings(
        bundle_disabled.env,
        bundle_disabled.user.user_id,
        UserAiSettings(
            enabled=False,
            provider="opencode_go_openai",
            api_key="sk-live-key",
            default_model="glm-5",
        ),
    )
    assert isinstance(resolve_llm_client(bundle_disabled), HermesClient)

    # 3) ai_settings.enabled == True with api_key -> NativeLlmClient
    bundle_native = _make_runtime_bundle(tmp_path / "case3", llm_provider="hermes")
    save_user_ai_settings(
        bundle_native.env,
        bundle_native.user.user_id,
        UserAiSettings(
            enabled=True,
            provider="opencode_go_openai",
            api_key="sk-live-key",
            default_model="glm-5",
        ),
    )
    assert isinstance(resolve_llm_client(bundle_native), NativeLlmClient)

    # 4) ai_settings.enabled == True with local base_url and no api_key -> NativeLlmClient
    bundle_local = _make_runtime_bundle(tmp_path / "case4", llm_provider="hermes")
    save_user_ai_settings(
        bundle_local.env,
        bundle_local.user.user_id,
        UserAiSettings(
            enabled=True,
            provider="openai_compatible",
            base_url="http://localhost:11434/v1",
            api_key="",
            default_model="qwen2.5:14b",
        ),
    )
    assert isinstance(resolve_llm_client(bundle_local), NativeLlmClient)

    # 5) ai_settings.enabled == True with remote provider and no api_key -> HermesClient
    bundle_missing_key = _make_runtime_bundle(tmp_path / "case5", llm_provider="hermes")
    save_user_ai_settings(
        bundle_missing_key.env,
        bundle_missing_key.user.user_id,
        UserAiSettings(
            enabled=True,
            provider="opencode_go_openai",
            api_key="",
            default_model="glm-5",
        ),
    )
    assert isinstance(resolve_llm_client(bundle_missing_key), HermesClient)
