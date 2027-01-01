"""PydanticAI tools and shared compilation helpers for the per-offer AI chat agent."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic_ai import Agent, RunContext

from app.backend.ai import chat_schemas as cs
from app.backend.ai.chat_store import save_cv_history_version
from app.backend.cv_engine import qa_cv_gate as qa
from app.backend.cv_engine import rendercv_runner as rcv
from app.shared.config import PiiSettings, RuntimeBundle, load_pii_for_user
from app.shared.contracts import JobOffer, MasterFacts, TailoredCvDraft, TrackProfile

PiiLoader = Callable[[], PiiSettings | None]
SuggestedStatus = Literal["shortlisted", "prepared", "applied"]


class OfferCvCompiler(Protocol):
    def __call__(
        self,
        draft: TailoredCvDraft,
        *,
        master_facts: MasterFacts,
        track: TrackProfile,
        output_pdf_path: Path,
        target_language: cs.OfferCvLanguage,
        allow_translation: bool,
    ) -> rcv.RenderedCvArtifact: ...


@dataclass
class OfferChatDeps:
    """Typed dependencies injected into per-offer chat agent tools (zero PII in prompts)."""

    bundle: RuntimeBundle
    job_id: int
    offer: JobOffer
    track: TrackProfile
    scoped_facts: MasterFacts
    target_language: cs.OfferCvLanguage
    mode: cs.OfferChatMode
    pii_loader: PiiLoader | None = None
    cv_compiler: OfferCvCompiler | None = None
    compiled_versions: list[cs.CompiledCvHistoryItem] = field(default_factory=list)
    url_prefix: str = ""


def history_url_prefix(user_id: str, job_id: int, track_id: str) -> str:
    return f"/api/users/{user_id}/jobs/{job_id}/tracks/{track_id}/cv-history"


def source_language_for_track(track: TrackProfile, default_locale: str) -> cs.OfferCvLanguage:
    resolved = rcv.normalize_rendercv_locale(track.cv_settings.locale or default_locale)
    return "en" if resolved == "english" else "es"


def build_versioned_pdf_path(
    bundle: RuntimeBundle, *, job_id: int, track_id: str, language: cs.OfferCvLanguage
) -> Path:
    base_dir = bundle.env.jobhunter_data_dir / "cvs" / bundle.user.user_id / track_id / "history"
    base_dir.mkdir(parents=True, exist_ok=True)
    return (
        base_dir
        / f"cv_{track_id}_job_{job_id}_{language}_v{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}.pdf"
    )


def compile_offer_cv_artifact(
    draft: TailoredCvDraft,
    *,
    bundle: RuntimeBundle,
    track: TrackProfile,
    output_pdf_path: Path,
    target_language: cs.OfferCvLanguage,
    allow_translation: bool,
    pii_loader: PiiLoader | None = None,
    cv_compiler: OfferCvCompiler | None = None,
) -> rcv.RenderedCvArtifact:
    """Compile a CV PDF strictly outside any SQLite transaction."""
    common: dict[str, Any] = {
        "master_facts": bundle.master_facts,
        "track": track,
        "output_pdf_path": output_pdf_path,
        "target_language": target_language,
        "allow_translation": allow_translation,
    }
    if cv_compiler is not None:
        return cv_compiler(draft, **common)
    pii = (pii_loader() if pii_loader else None) or load_pii_for_user(
        bundle.user.user_id, env=bundle.env
    )
    return rcv.render_validated_cv_pdf(
        draft,
        **common,
        pii=pii,
        default_locale=bundle.config.app.default_locale,
        strict_qa=False,
    )


def _dump_v(item: qa.QaViolation) -> dict[str, str]:
    return {"code": item.code, "field_path": item.field_path, "message": item.message}


def _validate_draft(
    deps: OfferChatDeps, draft: TailoredCvDraft, lang: cs.OfferCvLanguage
) -> tuple[bool, list[dict[str, str]], list[dict[str, str]]]:
    allow_tr = lang != source_language_for_track(deps.track, deps.bundle.config.app.default_locale)
    vs = qa.validate_tailored_cv(
        draft, deps.bundle.master_facts, deps.track, allow_translation=allow_tr
    ).violations
    return (
        allow_tr,
        [_dump_v(v) for v in vs if v.code in qa.HARD_BLOCK_VIOLATION_CODES],
        [_dump_v(v) for v in vs if v.code not in qa.HARD_BLOCK_VIOLATION_CODES],
    )


def _err(error: str, blocks: list[dict[str, str]] | None = None) -> dict[str, Any]:
    return {"ok": False, "error": error, "hard_blocks": blocks or []}


def _merge_warnings(
    soft: list[dict[str, str]], extra: list[qa.QaViolation]
) -> list[cs.ChatQaViolation]:
    dedup = {(d["code"], d["field_path"], d["message"]): d for d in (*soft, *map(_dump_v, extra))}
    return [cs.ChatQaViolation(**d) for d in dedup.values()]


def register_offer_chat_tools(agent: Agent[OfferChatDeps, str]) -> None:
    """Register draft proposal, PDF compilation, and status suggestion tools on the chat agent."""

    @agent.tool
    def propose_cv_draft(ctx: RunContext[OfferChatDeps], draft: TailoredCvDraft) -> dict[str, Any]:
        """Valida un borrador de CV sin bloquear avisos suaves y lo devuelve listo para editar."""
        _, hard_blocks, qa_warnings = _validate_draft(ctx.deps, draft, ctx.deps.target_language)
        summary = (
            "El borrador tiene bloqueos críticos que debés corregir antes de compilar."
            if hard_blocks
            else f"Borrador listo para editar o compilar ({len(qa_warnings)} aviso(s) de QA)."
            if qa_warnings
            else "Borrador validado sin observaciones, listo para editar o compilar en PDF."
        )
        return {
            "draft": draft.model_dump(mode="json"),
            "qa_warnings": qa_warnings,
            "hard_blocks": hard_blocks,
            "summary": summary,
        }

    @agent.tool
    def compile_cv_pdf(
        ctx: RunContext[OfferChatDeps],
        draft: TailoredCvDraft,
        language: cs.OfferCvLanguage | None = None,
    ) -> dict[str, Any]:
        """Compila un PDF versionado del CV en el historial de la oferta, bloqueando PII/vacíos."""
        deps = ctx.deps
        lang: cs.OfferCvLanguage = language or deps.target_language
        allow_tr, hard_blocks, soft_warnings = _validate_draft(deps, draft, lang)
        if hard_blocks:
            return _err("Compilación bloqueada por PII o secciones vacías.", hard_blocks)
        pdf_path = build_versioned_pdf_path(
            deps.bundle, job_id=deps.job_id, track_id=deps.track.track_id, language=lang
        )
        try:
            artifact = compile_offer_cv_artifact(
                draft,
                bundle=deps.bundle,
                track=deps.track,
                output_pdf_path=pdf_path,
                target_language=lang,
                allow_translation=allow_tr,
                pii_loader=deps.pii_loader,
                cv_compiler=deps.cv_compiler,
            )
        except qa.CvHallucinationError as exc:
            return _err("Bloqueo de validación.", [_dump_v(v) for v in exc.violations])
        except rcv.RenderCvExecutionError:
            return _err("Error al compilar el PDF con RenderCV.")

        warnings = _merge_warnings(soft_warnings, artifact.qa_warnings)
        uid = deps.bundle.user.user_id
        saved = save_cv_history_version(
            deps.bundle.env.jobhunter_db_path,
            user_id=uid,
            job_id=deps.job_id,
            track_id=deps.track.track_id,
            language=lang,
            pdf_path=artifact.pdf_path,
            draft=draft,
            qa_warnings=warnings,
            url_prefix=deps.url_prefix or history_url_prefix(uid, deps.job_id, deps.track.track_id),
            set_primary=True,
        )
        deps.compiled_versions.append(saved)
        return {
            "ok": True,
            "version": saved.model_dump(mode="json"),
            "qa_warnings": [w.model_dump(mode="json") for w in warnings],
        }

    @agent.tool
    def suggest_status_change(
        ctx: RunContext[OfferChatDeps], target_status: SuggestedStatus, reason: str
    ) -> dict[str, Any]:
        """Sugiere cambiar el estado de la postulación sin modificar la base de datos."""
        del ctx
        return {
            "target_status": target_status,
            "reason": reason.strip(),
            "requires_confirmation": True,
        }
