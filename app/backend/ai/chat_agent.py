"""PydanticAI streaming chat agent and Vercel AI SDK v6 dispatcher for per-offer chats."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
from fastapi import Request, Response
from pydantic_ai import Agent, RunContext
from pydantic_ai.models import Model
from pydantic_ai.run import AgentRunResult
from pydantic_ai.ui.vercel_ai import VercelAIAdapter
from pydantic_ai.ui.vercel_ai.response_types import BaseChunk, ErrorChunk

from app.backend.ai import chat_tools as ct
from app.backend.ai import config as ai_cfg
from app.backend.ai import provider as ai_prov
from app.backend.ai.chat_schemas import OfferChatMode, OfferCvLanguage
from app.backend.ai.chat_store import append_chat_message, load_offer_for_chat
from app.backend.llm.hermes_client import (
    DEFAULT_SKILLS_DIR,
    filter_facts_for_track,
    load_production_skill,
)
from app.shared.config import RuntimeBundle

_STATIC_CHAT_RULES = (
    "## Reglas obligatorias del asistente de chat por oferta (job-hunter)\n"
    "- Respondé siempre al usuario en español claro, conciso y accionable.\n"
    "- Redactá el borrador de CV (`TailoredCvDraft`) en el `target_language` (`es` o `en`).\n"
    "- Cero PII: nunca inventes, solicites ni incluyas correos, teléfonos, direcciones ni nombres "
    "personales en el borrador del CV; los datos de contacto se inyectan offline al compilar.\n"
    "- Usá estrictamente hechos de `master_facts` con sus `EVIDENCE:...` exactos; nunca inventes "
    "métricas, empresas, cargos ni fechas.\n"
    "- Para cambios de estado usá solo `suggest_status_change` (nunca afirmes que ya cambió)."
)


def _build_dynamic_instructions(ctx: RunContext[ct.OfferChatDeps]) -> str:
    deps = ctx.deps
    context_payload = {
        "job_offer": deps.offer.model_dump(mode="json", exclude={"raw_payload"}),
        "track_profile": deps.track.model_dump(mode="json"),
        "master_facts": deps.scoped_facts.model_dump(mode="json"),
        "target_language": deps.target_language,
        "max_pages": deps.track.cv_settings.max_pages,
        "mode": deps.mode,
    }
    if deps.mode == "quick":
        guidance = (
            "Modo activo: `quick`. Armá el borrador con `propose_cv_draft` y compilá el PDF "
            "directamente con `compile_cv_pdf` en `target_language`, explicando brevemente cada "
            "paso. Si corresponde, sugerí cambio de estado con `suggest_status_change`."
        )
    else:
        guidance = (
            "Modo activo: `interactive`. Si falta foco o intención, hacé 1 a 3 preguntas breves "
            "y concretas. Cuando tengas contexto, proponé borrador editable con `propose_cv_draft` "
            "y compilá con `compile_cv_pdf` cuando el usuario lo apruebe o pida."
        )
    serialized = json.dumps(context_payload, ensure_ascii=False, indent=2)
    return f"{guidance}\n\n## Contexto (JSON libre de PII)\n```json\n{serialized}\n```"


def build_offer_chat_agent(
    model: Model | None = None, *, skills_dir: Path = DEFAULT_SKILLS_DIR
) -> Agent[ct.OfferChatDeps, str]:
    """Construct the per-offer PydanticAI chat agent with CV skill, rules, and tools."""
    skill_text = load_production_skill("cv-tailor-rendercv", skills_dir)
    agent: Agent[ct.OfferChatDeps, str] = Agent(
        model,
        deps_type=ct.OfferChatDeps,
        output_type=str,
        instructions=f"{_STATIC_CHAT_RULES}\n\n{skill_text}",
    )
    agent.instructions(_build_dynamic_instructions)
    ct.register_offer_chat_tools(agent)
    return agent


def _validate_native_chat_settings(settings: ai_cfg.UserAiSettings) -> None:
    if not settings.enabled:
        raise ai_cfg.AiConfigurationError(
            "La IA nativa está desactivada. Activala en Configurar IA para usar el chat."
        )
    effective_url = ai_cfg.resolve_effective_base_url(settings)
    if not effective_url:
        raise ai_cfg.AiConfigurationError("Falta configurar una URL base válida en Configurar IA.")
    if not settings.api_key.strip() and not ai_cfg.is_local_base_url(effective_url):
        raise ai_cfg.AiConfigurationError(
            "Falta configurar la clave API para tu proveedor remoto en Configurar IA."
        )
    try:
        ai_cfg.resolve_model_for_role(settings, "chat")
    except ValueError as exc:
        raise ai_cfg.AiConfigurationError(str(exc)) from exc


def _extract_last_user_message(payload: dict[str, Any]) -> dict[str, Any] | None:
    raw_messages = payload.get("messages")
    if payload.get("trigger") == "regenerate-message" or not isinstance(raw_messages, list):
        return None
    if not raw_messages:
        return None
    last = raw_messages[-1]
    if not isinstance(last, dict) or last.get("role") != "user":
        return None
    raw_parts = last.get("parts")
    if isinstance(raw_parts, list) and raw_parts:
        parts = raw_parts
    else:
        text = str(last.get("content") or "").strip()
        parts = [{"type": "text", "text": text}] if text else []
    if not parts:
        return None
    return {"id": str(last.get("id") or f"user-{uuid4().hex[:12]}"), "role": "user", "parts": parts}


def _parse_stream_body(
    raw_body: bytes, *, default_language: OfferCvLanguage
) -> tuple[OfferChatMode, OfferCvLanguage, dict[str, Any] | None]:
    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("El cuerpo de la solicitud de chat no es un JSON válido.") from exc
    if not isinstance(payload, dict):
        raise ValueError("El cuerpo de la solicitud de chat debe ser un objeto JSON.")
    raw_mode = payload.get("mode", "interactive")
    if raw_mode not in ("quick", "interactive"):
        raise ValueError("El modo de chat debe ser 'quick' o 'interactive'.")
    raw_lang = payload.get("language") or default_language
    if raw_lang not in ("es", "en"):
        raise ValueError("El idioma del CV debe ser 'es' o 'en'.")
    return raw_mode, raw_lang, _extract_last_user_message(payload)


async def dispatch_offer_chat_stream(
    request: Request,
    *,
    bundle: RuntimeBundle,
    job_id: int,
    track_id: str,
    pii_loader: ct.PiiLoader | None = None,
    cv_compiler: ct.OfferCvCompiler | None = None,
    model_override: Model | None = None,
    http_transport: httpx2.AsyncBaseTransport | None = None,
    skills_dir: Path = DEFAULT_SKILLS_DIR,
) -> Response:
    """Stream a Vercel AI SDK v6 response for one offer/track with WAL-safe persistence."""
    track = bundle.tracks.get(track_id)
    if track is None:
        raise KeyError(f"No se encontró el perfil '{track_id}'.")
    offer = load_offer_for_chat(bundle.env.jobhunter_db_path, job_id=job_id)

    uid = bundle.user.user_id
    settings = ai_cfg.load_user_ai_settings(bundle.env, uid)
    if model_override is None:
        _validate_native_chat_settings(settings)

    default_lang = ct.source_language_for_track(track, bundle.config.app.default_locale)
    mode, target_language, user_msg = _parse_stream_body(
        await request.body(), default_language=default_lang
    )
    agent = build_offer_chat_agent(model=model_override, skills_dir=skills_dir)
    adapter = await VercelAIAdapter.from_request(request, agent=agent, sdk_version=6)

    if user_msg is not None:
        append_chat_message(
            bundle.env.jobhunter_db_path,
            user_id=uid,
            job_id=job_id,
            track_id=track_id,
            role="user",
            content=user_msg,
        )

    deps = ct.OfferChatDeps(
        bundle=bundle,
        job_id=job_id,
        offer=offer,
        track=track,
        scoped_facts=filter_facts_for_track(bundle.master_facts, track),
        target_language=target_language,
        mode=mode,
        pii_loader=pii_loader,
        cv_compiler=cv_compiler,
        url_prefix=ct.history_url_prefix(uid, job_id, track_id),
    )
    session_id = ai_prov.build_opencode_session_id(user_id=uid, scope=f"job-{job_id}-{track_id}")
    secret_key = settings.api_key

    def _on_complete(result: AgentRunResult[str]) -> None:
        for ui_msg in VercelAIAdapter.dump_messages(result.new_messages(), sdk_version=6):
            if ui_msg.role != "assistant":
                continue
            append_chat_message(
                bundle.env.jobhunter_db_path,
                user_id=uid,
                job_id=job_id,
                track_id=track_id,
                role="assistant",
                content=ui_msg.model_dump(mode="json", by_alias=True),
            )

    async def _run_sanitized(active_model: Model) -> AsyncIterator[BaseChunk]:
        async for chunk in adapter.run_stream(
            model=active_model, deps=deps, on_complete=_on_complete
        ):
            if isinstance(chunk, ErrorChunk):
                safe = ai_cfg.sanitize_error_message(chunk.error_text, secret_key)
                yield ErrorChunk(error_text=safe)
            else:
                yield chunk

    async def _stream_events() -> AsyncIterator[BaseChunk]:
        try:
            if model_override is not None:
                async for chunk in _run_sanitized(model_override):
                    yield chunk
                return
            async with ai_prov.build_provider_http_client(
                settings, session_id=session_id, transport=http_transport
            ) as http_client:
                model = ai_prov.build_pydantic_ai_model(
                    settings, role="chat", session_id=session_id, http_client=http_client
                )
                async for chunk in _run_sanitized(model):
                    yield chunk
        except Exception as exc:
            yield ErrorChunk(error_text=ai_cfg.sanitize_error_message(str(exc), secret_key))

    return adapter.streaming_response(_stream_events())
