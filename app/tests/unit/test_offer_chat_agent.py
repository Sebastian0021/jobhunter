"""Offline deterministic TDD tests for the per-offer PydanticAI streaming chat agent."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Literal

import httpx2
from fastapi import Request
from fastapi.testclient import TestClient
from pydantic_ai.models.function import AgentInfo, DeltaThinkingPart, DeltaToolCall, FunctionModel
from pydantic_ai.models.openai import OpenAIChatModel

from app.backend.ai import (
    UserAiSettings,
    build_pydantic_ai_model,
    dispatch_offer_chat_stream,
    save_user_ai_settings,
)
from app.backend.api.main import create_app
from app.backend.cv_engine.rendercv_runner import RenderedCvArtifact
from app.shared.config import PiiSettings, RuntimeBundle
from app.shared.contracts import (
    MasterFacts,
    TailoredCvDraft,
    TailoredExperienceItem,
    TailoredTextClaim,
    TrackProfile,
)
from app.shared.db import init_db, write_transaction
from app.tests.api_env import build_api_test_env


def _insert_job(db_path: Path, external_id: str = "ext-agent-1") -> int:
    conn = init_db(db_path)
    try:
        with write_transaction(conn):
            cur = conn.execute(
                """
                INSERT INTO jobs (
                    source_id, external_id, dedup_hash, title, company, url,
                    description_raw, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    "mock",
                    external_id,
                    f"hash-{external_id}",
                    "Senior Backend Engineer",
                    "Northstar Ledger",
                    f"https://example.invalid/jobs/{external_id}",
                    "Python, FastAPI, SQLite WAL, REST APIs and background workers.",
                    "2026-12-31T10:00:00Z",
                ),
            )
            return int(cur.lastrowid or 0)
    finally:
        conn.close()


def _valid_draft(
    headline: str = "Backend Engineer",
    summary_text: str = "Built and maintained REST APIs and background workers.",
) -> dict[str, Any]:
    return TailoredCvDraft(
        track_id="backend-systems",
        headline=headline,
        summary=[
            TailoredTextClaim(
                evidence_id="EVIDENCE:SUMMARY-TECH-01",
                text=summary_text,
            )
        ],
        experience=[
            TailoredExperienceItem(
                evidence_id="EVIDENCE:EXP-TECH-01",
                organization="Northstar Ledger Labs",
                role="Backend Engineer",
                start_date="2022-03",
                end_date="2025-01",
                highlights=[
                    TailoredTextClaim(
                        evidence_id="EVIDENCE:EXP-TECH-01-H1",
                        text="Reduced API p95 latency by 35% through query indexing and caching.",
                    )
                ],
            )
        ],
    ).model_dump(mode="json")


def _make_fake_compiler():
    def _compile(
        draft: TailoredCvDraft,
        *,
        master_facts: MasterFacts,
        track: TrackProfile,
        output_pdf_path: Path,
        target_language: Literal["es", "en"],
        allow_translation: bool,
    ) -> RenderedCvArtifact:
        del master_facts, allow_translation
        output_pdf_path.parent.mkdir(parents=True, exist_ok=True)
        output_pdf_path.write_bytes(f"%PDF-1.4\n%{draft.headline}-{target_language}\n".encode())
        return RenderedCvArtifact(
            track_id=track.track_id,
            pdf_path=output_pdf_path,
            form_answers={},
            evidence_ids_used=["EVIDENCE:EXP-TECH-01"],
            page_count=1,
            qa_warnings=[],
        )

    return _compile


def _parse_sse_chunks(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in raw_text.splitlines():
        if not line.startswith("data: "):
            continue
        payload = line[6:].strip()
        if payload == "[DONE]":
            continue
        events.append(json.loads(payload))
    return events


def _has_tool_return(messages: list[Any], tool_name: str | None = None) -> bool:
    for msg in messages:
        for part in getattr(msg, "parts", ()):
            if getattr(part, "part_kind", None) == "tool-return" and (
                tool_name is None or getattr(part, "tool_name", None) == tool_name
            ):
                return True
    return False


def _chat_payload(
    text: str,
    *,
    msg_id: str = "user-msg-1",
    mode: str = "interactive",
    language: str = "es",
) -> dict[str, Any]:
    return {
        "id": "offer-chat-1",
        "trigger": "submit-message",
        "messages": [
            {
                "id": msg_id,
                "role": "user",
                "parts": [{"type": "text", "text": text}],
            }
        ],
        "mode": mode,
        "language": language,
    }


def test_opencode_go_openai_model_enables_reasoning_content_thinking_profile(
    tmp_path: Path,
) -> None:
    settings = UserAiSettings(
        enabled=True,
        provider="opencode_go_openai",
        api_key="sk-opencode-test-key",
        default_model="glm-5.3",
    )
    model = build_pydantic_ai_model(settings, role="chat", session_id="jh-default-job-1")
    assert isinstance(model, OpenAIChatModel)
    assert model.profile.get("supports_thinking") is True
    assert model.profile.get("openai_chat_thinking_field") == "reasoning_content"

    # End-to-end streaming via httpx2.MockTransport verifying reasoning_content -> reasoning-delta
    env = build_api_test_env(tmp_path, with_profiles=True)
    save_user_ai_settings(env, "default", settings)
    job_id = _insert_job(env.jobhunter_db_path, external_id="ext-ocg-1")
    seen_headers: list[dict[str, str]] = []

    sse_payloads = [
        {
            "id": "chatcmpl-ocg-1",
            "object": "chat.completion.chunk",
            "created": 1700000000,
            "model": "glm-5.3",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "role": "assistant",
                        "reasoning_content": "Revisando requisitos clave de FastAPI.",
                    },
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "chatcmpl-ocg-1",
            "object": "chat.completion.chunk",
            "created": 1700000000,
            "model": "glm-5.3",
            "choices": [
                {
                    "index": 0,
                    "delta": {"content": "Podemos destacar tu experiencia en APIs REST."},
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "chatcmpl-ocg-1",
            "object": "chat.completion.chunk",
            "created": 1700000000,
            "model": "glm-5.3",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        },
    ]
    sse_bytes = (
        "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in sse_payloads) + "data: [DONE]\n\n"
    ).encode("utf-8")

    def handler(req: httpx2.Request) -> httpx2.Response:
        seen_headers.append(dict(req.headers))
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse_bytes,
        )

    async def stream_handler(request: Request, bundle: RuntimeBundle, jid: int, tid: str):
        return await dispatch_offer_chat_stream(
            request,
            bundle=bundle,
            job_id=jid,
            track_id=tid,
            http_transport=httpx2.MockTransport(handler),
        )

    client = TestClient(create_app(env, offer_chat_stream_handler=stream_handler))
    res = client.post(
        f"/api/users/default/jobs/{job_id}/tracks/backend-systems/chat/stream",
        json=_chat_payload("¿Qué destacamos para esta oferta?"),
    )
    assert res.status_code == 200
    assert res.headers.get("x-vercel-ai-ui-message-stream") == "v1"
    assert len(seen_headers) == 1
    assert seen_headers[0].get("x-opencode-session") == f"jh-default-job-{job_id}-backend-systems"

    chunks = _parse_sse_chunks(res.text)
    reasoning_deltas = [c["delta"] for c in chunks if c.get("type") == "reasoning-delta"]
    text_deltas = [c["delta"] for c in chunks if c.get("type") == "text-delta"]
    assert "Revisando requisitos clave de FastAPI." in "".join(reasoning_deltas)
    assert "Podemos destacar tu experiencia en APIs REST." in "".join(text_deltas)


def test_offer_chat_stream_emits_reasoning_tool_and_text_chunks_without_pii(
    tmp_path: Path,
) -> None:
    env = build_api_test_env(tmp_path, with_profiles=True)
    job_id = _insert_job(env.jobhunter_db_path, external_id="ext-pii-1")
    secret_pii = PiiSettings(
        _env_file=None,
        candidate_full_name="CANDIDATO SECRETO UNICORNIO",
        candidate_email="secreto.pii@private.invalid",
        candidate_phone="+54 9 11 9876-5432",
        candidate_location="Calle Falsa 123",
    )
    captured_prompts: list[str] = []

    async def stream_fn(messages: list[Any], info: AgentInfo):
        captured_prompts.append(str(info.instructions or ""))
        captured_prompts.append(str(messages))
        if not _has_tool_return(messages, "propose_cv_draft"):
            yield {0: DeltaThinkingPart(content="Analizando la oferta sin datos personales.")}
            yield {
                1: DeltaToolCall(
                    name="propose_cv_draft",
                    json_args=json.dumps({"draft": _valid_draft("Senior Backend Engineer")}),
                )
            }
        else:
            yield "Te armé un borrador editable enfocado en FastAPI y SQLite."

    async def stream_handler(request: Request, bundle: RuntimeBundle, jid: int, tid: str):
        return await dispatch_offer_chat_stream(
            request,
            bundle=bundle,
            job_id=jid,
            track_id=tid,
            pii_loader=lambda: secret_pii,
            model_override=FunctionModel(stream_function=stream_fn),
        )

    client = TestClient(create_app(env, offer_chat_stream_handler=stream_handler))
    res = client.post(
        f"/api/users/default/jobs/{job_id}/tracks/backend-systems/chat/stream",
        json=_chat_payload("Armame un borrador para revisar."),
    )
    assert res.status_code == 200
    assert res.headers.get("x-vercel-ai-ui-message-stream") == "v1"

    combined_llm_input = "\n".join(captured_prompts)
    for forbidden in (
        secret_pii.candidate_full_name,
        secret_pii.candidate_email,
        secret_pii.candidate_phone,
        secret_pii.candidate_location,
    ):
        assert forbidden not in combined_llm_input

    chunks = _parse_sse_chunks(res.text)
    chunk_types = {c.get("type") for c in chunks}
    assert "reasoning-delta" in chunk_types
    assert "tool-input-available" in chunk_types
    assert "tool-output-available" in chunk_types
    assert "text-delta" in chunk_types

    tool_outputs = [c for c in chunks if c.get("type") == "tool-output-available"]
    assert len(tool_outputs) == 1
    assert tool_outputs[0]["output"]["draft"]["headline"] == "Senior Backend Engineer"
    assert tool_outputs[0]["output"]["hard_blocks"] == []

    # Secret API key must never leak in error SSE chunks
    save_user_ai_settings(
        env,
        "default",
        UserAiSettings(
            enabled=True,
            provider="opencode_go_openai",
            api_key="sk-ultra-secret-token-777",
            default_model="glm-5.3",
        ),
    )

    def failing_handler(_req: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("Upstream rejected key sk-ultra-secret-token-777")

    async def failing_stream_handler(request: Request, bundle: RuntimeBundle, jid: int, tid: str):
        return await dispatch_offer_chat_stream(
            request,
            bundle=bundle,
            job_id=jid,
            track_id=tid,
            http_transport=httpx2.MockTransport(failing_handler),
        )

    err_client = TestClient(create_app(env, offer_chat_stream_handler=failing_stream_handler))
    err_res = err_client.post(
        f"/api/users/default/jobs/{job_id}/tracks/backend-systems/chat/stream",
        json=_chat_payload("Probando error"),
    )
    assert err_res.status_code == 200
    assert "sk-ultra-secret-token-777" not in err_res.text
    err_chunks = [c for c in _parse_sse_chunks(err_res.text) if c.get("type") == "error"]
    assert len(err_chunks) == 1
    assert "[REDACTED]" in err_chunks[0]["errorText"]


def test_quick_mode_proposes_and_compiles_pdf_into_history(tmp_path: Path) -> None:
    env = build_api_test_env(tmp_path, with_profiles=True)
    job_id = _insert_job(env.jobhunter_db_path, external_id="ext-quick-1")
    seen_instructions: list[str] = []

    async def stream_fn(messages: list[Any], info: AgentInfo):
        seen_instructions.append(str(info.instructions or ""))
        draft_dict = _valid_draft("Backend Engineer — FastAPI")
        if not _has_tool_return(messages, "propose_cv_draft"):
            yield {0: DeltaThinkingPart(content="Modo rápido: preparo borrador y compilo PDF.")}
            yield {
                1: DeltaToolCall(
                    name="propose_cv_draft",
                    json_args=json.dumps({"draft": draft_dict}),
                )
            }
        elif not _has_tool_return(messages, "compile_cv_pdf"):
            yield {
                0: DeltaToolCall(
                    name="compile_cv_pdf",
                    json_args=json.dumps({"draft": draft_dict, "language": "en"}),
                )
            }
        else:
            yield "Compilé tu CV en inglés y lo guardé como versión principal."

    fake_compiler = _make_fake_compiler()

    async def stream_handler(request: Request, bundle: RuntimeBundle, jid: int, tid: str):
        return await dispatch_offer_chat_stream(
            request,
            bundle=bundle,
            job_id=jid,
            track_id=tid,
            cv_compiler=fake_compiler,
            model_override=FunctionModel(stream_function=stream_fn),
        )

    client = TestClient(
        create_app(env, offer_cv_compiler=fake_compiler, offer_chat_stream_handler=stream_handler)
    )
    base = f"/api/users/default/jobs/{job_id}/tracks/backend-systems"
    res = client.post(
        f"{base}/chat/stream",
        json=_chat_payload("Generá el CV en inglés directo", mode="quick", language="en"),
    )
    assert res.status_code == 200
    assert any("quick" in inst.lower() for inst in seen_instructions)

    chunks = _parse_sse_chunks(res.text)
    compile_outputs = [
        c["output"]
        for c in chunks
        if c.get("type") == "tool-output-available"
        and isinstance(c.get("output"), dict)
        and "version" in c["output"]
    ]
    assert len(compile_outputs) == 1
    assert compile_outputs[0]["ok"] is True
    assert compile_outputs[0]["version"]["language"] == "en"
    assert compile_outputs[0]["version"]["is_primary"] is True

    state = client.get(f"{base}/chat").json()
    assert len(state["cv_history"]) == 1
    version = state["cv_history"][0]
    assert version["language"] == "en"
    assert version["is_primary"] is True
    assert state["latest_draft"] is not None
    assert state["latest_draft"]["headline"] == "Backend Engineer — FastAPI"

    pdf_res = client.get(version["pdf_url"])
    assert pdf_res.status_code == 200
    assert pdf_res.headers["content-type"].startswith("application/pdf")
    assert b"Backend Engineer" in pdf_res.content


def test_compile_cv_tool_returns_actionable_qa_warnings_and_blocks_pii(tmp_path: Path) -> None:
    env = build_api_test_env(tmp_path, with_profiles=True)
    job_id = _insert_job(env.jobhunter_db_path, external_id="ext-qa-1")
    fake_compiler = _make_fake_compiler()

    warning_draft = _valid_draft(
        headline="Backend Engineer",
        summary_text="Built REST APIs improving throughput by 999% with background workers.",
    )
    pii_draft = _valid_draft(
        headline="Backend Engineer",
        summary_text="Contact me at leaked.user@example.com for REST APIs.",
    )

    async def stream_fn(messages: list[Any], _info: AgentInfo):
        tool_returns = [
            p
            for m in messages
            for p in getattr(m, "parts", ())
            if getattr(p, "part_kind", None) == "tool-return"
        ]
        if len(tool_returns) == 0:
            yield {
                0: DeltaToolCall(
                    name="compile_cv_pdf",
                    json_args=json.dumps({"draft": warning_draft, "language": "es"}),
                )
            }
        elif len(tool_returns) == 1:
            yield {
                0: DeltaToolCall(
                    name="compile_cv_pdf",
                    json_args=json.dumps({"draft": pii_draft, "language": "es"}),
                )
            }
        else:
            yield "Compilé el primer borrador con avisos y bloqueé el segundo por contener PII."

    async def stream_handler(request: Request, bundle: RuntimeBundle, jid: int, tid: str):
        return await dispatch_offer_chat_stream(
            request,
            bundle=bundle,
            job_id=jid,
            track_id=tid,
            cv_compiler=fake_compiler,
            model_override=FunctionModel(stream_function=stream_fn),
        )

    client = TestClient(
        create_app(env, offer_cv_compiler=fake_compiler, offer_chat_stream_handler=stream_handler)
    )
    base = f"/api/users/default/jobs/{job_id}/tracks/backend-systems"
    res = client.post(
        f"{base}/chat/stream",
        json=_chat_payload("Compilá ambos borradores"),
    )
    assert res.status_code == 200

    tool_outputs = [
        c["output"] for c in _parse_sse_chunks(res.text) if c.get("type") == "tool-output-available"
    ]
    assert len(tool_outputs) == 2

    # First call: soft warning allowed, PDF compiled & persisted
    ok_res = tool_outputs[0]
    assert ok_res["ok"] is True
    assert len(ok_res["qa_warnings"]) >= 1
    assert ok_res["qa_warnings"][0]["code"] == "HALLUCINATED_METRIC"

    # Second call: PII hard-blocked, no PDF saved
    blocked_res = tool_outputs[1]
    assert blocked_res["ok"] is False
    assert blocked_res["error"]
    assert any(b["code"] == "PII_LEAK_DETECTED" for b in blocked_res["hard_blocks"])

    history = client.get(f"{base}/cv-history").json()["items"]
    assert len(history) == 1
    assert len(history[0]["qa_warnings"]) >= 1


def test_suggest_status_change_never_mutates_applications_table(tmp_path: Path) -> None:
    env = build_api_test_env(tmp_path, with_profiles=True)
    job_id = _insert_job(env.jobhunter_db_path, external_id="ext-status-1")

    conn = init_db(env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                """
                INSERT INTO applications (job_id, track_id, status, notes, updated_at)
                VALUES (?, ?, ?, ?, ?);
                """,
                (job_id, "backend-systems", "discovered", "initial", "2026-12-31T10:00:00Z"),
            )
    finally:
        conn.close()

    async def stream_fn(messages: list[Any], _info: AgentInfo):
        if not _has_tool_return(messages, "suggest_status_change"):
            yield {
                0: DeltaToolCall(
                    name="suggest_status_change",
                    json_args=json.dumps(
                        {
                            "target_status": "prepared",
                            "reason": "Tu CV ya está compilado y listo para postular.",
                        }
                    ),
                )
            }
        else:
            yield "Te sugerí mover la oferta a 'prepared' cuando confirmes."

    async def stream_handler(request: Request, bundle: RuntimeBundle, jid: int, tid: str):
        return await dispatch_offer_chat_stream(
            request,
            bundle=bundle,
            job_id=jid,
            track_id=tid,
            model_override=FunctionModel(stream_function=stream_fn),
        )

    client = TestClient(create_app(env, offer_chat_stream_handler=stream_handler))
    res = client.post(
        f"/api/users/default/jobs/{job_id}/tracks/backend-systems/chat/stream",
        json=_chat_payload("¿Debería marcar esta oferta como preparada?"),
    )
    assert res.status_code == 200
    tool_outputs = [
        c["output"] for c in _parse_sse_chunks(res.text) if c.get("type") == "tool-output-available"
    ]
    assert tool_outputs == [
        {
            "target_status": "prepared",
            "reason": "Tu CV ya está compilado y listo para postular.",
            "requires_confirmation": True,
        }
    ]

    conn_check = init_db(env.jobhunter_db_path)
    try:
        row = conn_check.execute(
            "SELECT status, notes FROM applications WHERE job_id = ? AND track_id = ?;",
            (job_id, "backend-systems"),
        ).fetchone()
    finally:
        conn_check.close()
    assert row is not None
    assert row["status"] == "discovered"
    assert row["notes"] == "initial"


def test_chat_stream_persists_user_and_assistant_turns_with_open_close_wal_safety(
    tmp_path: Path,
) -> None:
    env = build_api_test_env(tmp_path, with_profiles=True)
    job_id = _insert_job(env.jobhunter_db_path, external_id="ext-wal-1")

    # Disabled native AI returns 422 with clear Spanish guidance when using default handler
    default_client = TestClient(create_app(env))
    disabled_res = default_client.post(
        f"/api/users/default/jobs/{job_id}/tracks/backend-systems/chat/stream",
        json=_chat_payload("Hola sin IA configurada"),
    )
    assert disabled_res.status_code == 422
    assert "Configurar IA" in disabled_res.json()["detail"]

    concurrent_write_succeeded = False

    async def stream_fn(messages: list[Any], _info: AgentInfo):
        nonlocal concurrent_write_succeeded
        # Prove no SQLite transaction is held open during the LLM stream
        conn = sqlite3.connect(env.jobhunter_db_path, timeout=0.5, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO applications (user_id, job_id, track_id, status, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, job_id, track_id) DO UPDATE SET notes = excluded.notes;
                """,
                (
                    "default",
                    job_id,
                    "backend-systems",
                    "discovered",
                    "wal-concurrent-ok",
                    "2026-12-31T10:10:00Z",
                ),
            )
            conn.execute("COMMIT;")
            concurrent_write_succeeded = True
        finally:
            conn.close()

        if not _has_tool_return(messages, "suggest_status_change"):
            yield {0: DeltaThinkingPart(content="Verificando estado WAL.")}
            yield {
                1: DeltaToolCall(
                    name="suggest_status_change",
                    json_args=json.dumps(
                        {"target_status": "shortlisted", "reason": "Buen ajuste técnico."}
                    ),
                )
            }
        else:
            yield "Respuesta final persistida correctamente."

    async def stream_handler(request: Request, bundle: RuntimeBundle, jid: int, tid: str):
        return await dispatch_offer_chat_stream(
            request,
            bundle=bundle,
            job_id=jid,
            track_id=tid,
            model_override=FunctionModel(stream_function=stream_fn),
        )

    client = TestClient(create_app(env, offer_chat_stream_handler=stream_handler))
    base = f"/api/users/default/jobs/{job_id}/tracks/backend-systems"
    res = client.post(
        f"{base}/chat/stream",
        json=_chat_payload("Analizá esta oferta", msg_id="u-turn-1"),
    )
    assert res.status_code == 200
    assert concurrent_write_succeeded is True

    state = client.get(f"{base}/chat").json()
    messages = state["messages"]
    assert len(messages) >= 2
    assert messages[0]["role"] == "user"
    assert messages[0]["content"] == {
        "id": "u-turn-1",
        "role": "user",
        "parts": [{"type": "text", "text": "Analizá esta oferta"}],
    }

    assistant_msgs = [m for m in messages if m["role"] == "assistant"]
    assert len(assistant_msgs) >= 1
    all_assistant_parts = [
        part for msg in assistant_msgs for part in msg["content"].get("parts", [])
    ]
    part_types = {p.get("type") for p in all_assistant_parts}
    assert "reasoning" in part_types
    assert "tool-suggest_status_change" in part_types
    assert "text" in part_types
