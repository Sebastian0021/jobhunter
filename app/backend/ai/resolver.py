"""LLM client protocol and resolver (Wave 1 stub; completed in Wave 2A)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol

from app.backend.ai.config import (
    AiConnectionTestResult,
    UserAiSettings,
    resolve_effective_base_url,
)
from app.backend.llm.hermes_client import HermesClient
from app.shared.config import RuntimeBundle
from app.shared.contracts import (
    AtsScoreOutput,
    JobOffer,
    MasterFacts,
    TailoredCvDraft,
    TrackProfile,
)


class LlmClientProtocol(Protocol):
    """Minimal contract shared by HermesClient and NativeLlmClient."""

    def score_offer(
        self,
        offer: JobOffer,
        track: TrackProfile,
        master_facts: MasterFacts,
        *,
        respect_exclusion_windows: bool = False,
        now_utc: datetime | None = None,
    ) -> AtsScoreOutput: ...

    def tailor_cv(
        self,
        offer: JobOffer,
        track: TrackProfile,
        master_facts: MasterFacts,
        *,
        target_language: Literal["es", "en"] = "es",
        respect_exclusion_windows: bool = False,
        now_utc: datetime | None = None,
    ) -> TailoredCvDraft: ...


def resolve_llm_client(bundle: RuntimeBundle) -> LlmClientProtocol:
    """Return the active LLM client for a runtime bundle (Wave 1 delegates to HermesClient)."""
    return HermesClient.from_bundle(bundle)


def run_ai_connection_test(settings: UserAiSettings, *, user_id: str) -> AiConnectionTestResult:
    """Run a live connectivity test (Wave 1 stub replaced by NativeLlmClient in Wave 2A)."""
    _ = user_id
    return AiConnectionTestResult(
        ok=False,
        provider=settings.provider,
        model_used=settings.default_model,
        effective_base_url=resolve_effective_base_url(settings),
        latency_ms=0,
        error_detail="Motor de IA nativa pendiente de integración en Wave 2A.",
    )
