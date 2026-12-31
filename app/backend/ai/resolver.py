"""LLM client protocol and runtime resolver between NativeLlmClient and HermesClient."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol

from app.backend.ai.config import (
    AiConnectionTestResult,
    UserAiSettings,
    is_local_base_url,
    load_user_ai_settings,
    resolve_effective_base_url,
)
from app.backend.ai.native_client import NativeLlmClient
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
    """Select NativeLlmClient when enabled and ready, otherwise fallback to HermesClient."""
    if bundle.env.llm_provider == "mock":
        return HermesClient.from_bundle(bundle)

    ai_settings = load_user_ai_settings(bundle.env, bundle.user.user_id)
    if not ai_settings.enabled:
        return HermesClient.from_bundle(bundle)

    effective_url = resolve_effective_base_url(ai_settings)
    has_key = bool(ai_settings.api_key.strip())
    if effective_url and (has_key or is_local_base_url(effective_url)):
        return NativeLlmClient(
            ai_settings,
            user_id=bundle.user.user_id,
            scheduler=bundle.config.scheduler,
        )
    return HermesClient.from_bundle(bundle)


def run_ai_connection_test(settings: UserAiSettings, *, user_id: str) -> AiConnectionTestResult:
    """Run a live connectivity test via NativeLlmClient with sanitized error handling."""
    return NativeLlmClient(settings, user_id=user_id).test_connection()
