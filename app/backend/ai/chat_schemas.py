"""Strict Pydantic contracts for persistent per-offer AI chat and CV version history."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import ConfigDict, Field

from app.shared.contracts import StrictModel, TailoredCvDraft

OfferChatMode = Literal["quick", "interactive"]
OfferChatRole = Literal["user", "assistant", "system"]
OfferCvLanguage = Literal["es", "en"]


class _ChatApiModel(StrictModel):
    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)


class ChatQaViolation(_ChatApiModel):
    code: str
    field_path: str
    message: str


class OfferChatMessageView(_ChatApiModel):
    id: int = Field(ge=1)
    role: OfferChatRole
    content: dict[str, Any]
    created_at: str


class CompiledCvHistoryItem(_ChatApiModel):
    id: int = Field(ge=1)
    language: OfferCvLanguage
    pdf_url: str
    draft: TailoredCvDraft
    qa_warnings: list[ChatQaViolation] = Field(default_factory=list)
    is_primary: bool = False
    created_at: str


class OfferChatStateResponse(_ChatApiModel):
    session_id: str
    user_id: str
    job_id: int = Field(ge=1)
    track_id: str
    messages: list[OfferChatMessageView] = Field(default_factory=list)
    cv_history: list[CompiledCvHistoryItem] = Field(default_factory=list)
    latest_draft: TailoredCvDraft | None = None


class OfferCvHistoryResponse(_ChatApiModel):
    items: list[CompiledCvHistoryItem] = Field(default_factory=list)


class ClearOfferChatResponse(_ChatApiModel):
    deleted_messages: int = Field(ge=0)


class CompileOfferCvDraftRequest(_ChatApiModel):
    draft: TailoredCvDraft
    language: OfferCvLanguage = "es"
