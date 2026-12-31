"""Native PydanticAI LLM client (zero PII, evidence-bound outputs, sanitized errors)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Coroutine
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx2
from pydantic_ai import Agent
from pydantic_ai.models import Model

from app.backend.ai import config as ai_cfg
from app.backend.ai.provider import (
    build_opencode_session_id,
    build_provider_http_client,
    build_pydantic_ai_model,
)
from app.backend.llm.hermes_client import (
    DEFAULT_SKILLS_DIR,
    UtcExclusionWindowError,
    filter_facts_for_track,
    is_in_excluded_utc_window,
    load_production_skill,
)
from app.shared import contracts as c


def _run_coro[T](coro: Coroutine[Any, Any, T]) -> T:
    """Execute an async coroutine safely whether or not an event loop is already active."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _build_user_payload(
    offer: c.JobOffer,
    track: c.TrackProfile,
    scoped_facts: c.MasterFacts,
    *,
    target_language: Literal["es", "en"] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "job_offer": offer.model_dump(mode="json", exclude={"raw_payload"}),
        "track_profile": track.model_dump(mode="json"),
        "master_facts": scoped_facts.model_dump(mode="json"),
    }
    if target_language is not None:
        payload["target_language"] = target_language
        payload["max_pages"] = track.cv_settings.max_pages
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    return f"## Contexto de entrada (JSON libre de PII)\n```json\n{serialized}\n```\n"


class NativeLlmClient:
    """PydanticAI-backed LLM client implementing ``LlmClientProtocol`` without candidate PII."""

    def __init__(
        self,
        settings: ai_cfg.UserAiSettings,
        *,
        user_id: str,
        scheduler: c.SchedulerConfig | None = None,
        model_override: Model | None = None,
        http_transport: httpx2.AsyncBaseTransport | None = None,
        skills_dir: Path = DEFAULT_SKILLS_DIR,
    ) -> None:
        self.settings = settings
        self.user_id = user_id
        self.scheduler = scheduler or c.SchedulerConfig()
        self._model_override = model_override
        self._http_transport = http_transport
        self.skills_dir = skills_dir

    def _check_quiet_window(
        self, *, respect_exclusion_windows: bool, now_utc: datetime | None
    ) -> None:
        if not respect_exclusion_windows:
            return
        current = now_utc or datetime.now(UTC)
        if is_in_excluded_utc_window(current, self.scheduler):
            msg = f"Ejecución diferida por ventana de exclusión UTC activa ({current.isoformat()})."
            raise UtcExclusionWindowError(msg)

    def _invoke[T](
        self,
        *,
        active_settings: ai_cfg.UserAiSettings,
        role: ai_cfg.AiTaskRole,
        scope: str,
        user_prompt: str,
        output_type: type[T],
        instructions: str | None = None,
    ) -> T:
        try:
            ai_cfg.resolve_model_for_role(active_settings, role)
        except ValueError as exc:
            raise ai_cfg.AiConfigurationError(str(exc)) from exc

        session_id = build_opencode_session_id(user_id=self.user_id, scope=scope)

        async def _execute() -> T:
            if self._model_override is not None:
                agent = Agent(
                    self._model_override, output_type=output_type, instructions=instructions
                )
                return (await agent.run(user_prompt)).output

            async with build_provider_http_client(
                active_settings, session_id=session_id, transport=self._http_transport
            ) as http_client:
                model = build_pydantic_ai_model(
                    active_settings, role=role, session_id=session_id, http_client=http_client
                )
                agent = Agent(model, output_type=output_type, instructions=instructions)
                return (await agent.run(user_prompt)).output

        return _run_coro(_execute())

    def _run_skill_task[T](
        self,
        role: c.ModelTaskRole,
        skill_slug: str,
        offer: c.JobOffer,
        track: c.TrackProfile,
        master_facts: c.MasterFacts,
        output_type: type[T],
        *,
        target_language: Literal["es", "en"] | None = None,
        respect_exclusion_windows: bool = False,
        now_utc: datetime | None = None,
    ) -> T:
        self._check_quiet_window(
            respect_exclusion_windows=respect_exclusion_windows, now_utc=now_utc
        )
        scoped_facts = filter_facts_for_track(master_facts, track)
        instructions = load_production_skill(skill_slug, self.skills_dir)
        prompt = _build_user_payload(offer, track, scoped_facts, target_language=target_language)
        try:
            return self._invoke(
                active_settings=self.settings,
                role=role,
                scope=role.value,
                user_prompt=prompt,
                output_type=output_type,
                instructions=instructions,
            )
        except ai_cfg.AiConfigurationError:
            raise
        except Exception as exc:
            safe_detail = ai_cfg.sanitize_error_message(str(exc), self.settings.api_key)
            raise ai_cfg.AiExecutionError(
                f"Error al ejecutar IA nativa ({role.value}): {safe_detail}"
            ) from exc

    def score_offer(
        self,
        offer: c.JobOffer,
        track: c.TrackProfile,
        master_facts: c.MasterFacts,
        *,
        respect_exclusion_windows: bool = False,
        now_utc: datetime | None = None,
    ) -> c.AtsScoreOutput:
        """Score a prefiltered JobOffer against TrackProfile and scoped MasterFacts (zero PII)."""
        return self._run_skill_task(
            c.ModelTaskRole.SCORING,
            "ats-scorer",
            offer,
            track,
            master_facts,
            c.AtsScoreOutput,
            respect_exclusion_windows=respect_exclusion_windows,
            now_utc=now_utc,
        )

    def tailor_cv(
        self,
        offer: c.JobOffer,
        track: c.TrackProfile,
        master_facts: c.MasterFacts,
        *,
        target_language: Literal["es", "en"] = "es",
        respect_exclusion_windows: bool = False,
        now_utc: datetime | None = None,
    ) -> c.TailoredCvDraft:
        """Generate an evidence-bound TailoredCvDraft (zero PII) respecting target_language."""
        return self._run_skill_task(
            c.ModelTaskRole.TAILORING,
            "cv-tailor-rendercv",
            offer,
            track,
            master_facts,
            c.TailoredCvDraft,
            target_language=target_language,
            respect_exclusion_windows=respect_exclusion_windows,
            now_utc=now_utc,
        )

    def test_connection(self) -> ai_cfg.AiConnectionTestResult:
        """Run a lightweight connectivity check, reporting latency and scrubbing any secret."""
        started = time.perf_counter()
        effective_url = ai_cfg.resolve_effective_base_url(self.settings)
        probe_settings = self.settings.model_copy(update={"chat_model": ""})
        try:
            reply = self._invoke(
                active_settings=probe_settings,
                role="chat",
                scope="test-connection",
                user_prompt="Respondé únicamente con: OK",
                output_type=str,
            ).strip()
            ok, preview, error_detail = True, reply[:160], ""
        except Exception as exc:
            ok, preview = False, ""
            error_detail = ai_cfg.sanitize_error_message(str(exc), self.settings.api_key)

        return ai_cfg.AiConnectionTestResult(
            ok=ok,
            provider=self.settings.provider,
            model_used=self.settings.default_model.strip(),
            effective_base_url=effective_url,
            latency_ms=max(0, int((time.perf_counter() - started) * 1000)),
            reply_preview=preview,
            error_detail=error_detail,
        )
