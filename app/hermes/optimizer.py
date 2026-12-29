"""Career Optimizer: SQLite metrics aggregation, auditable proposals, and owner approval."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import Field

from app.backend.api.service import get_scraper_health
from app.backend.llm.hermes_client import (
    HermesClient,
    filter_facts_for_track,
    load_production_skill,
)
from app.hermes.guard import assert_telegram_owner, parse_proposal_callback
from app.hermes.profiles import (
    atomic_write_text,
    save_app_config_yaml,
    save_track_profile_yaml,
)
from app.shared.config import RuntimeBundle, load_app_config, load_tracks
from app.shared.contracts import (
    ApplicationStatus,
    ModelTaskRole,
    ScoreGrade,
    StrictModel,
    TrackSlug,
)
from app.shared.db import init_db

PROPOSALS_RELPATH = Path("hermes") / "proposals.json"
APPLIED_PIPELINE_STATUSES = frozenset(
    {
        ApplicationStatus.APPLIED.value,
        ApplicationStatus.REPLIED.value,
        ApplicationStatus.INTERVIEW.value,
        ApplicationStatus.OFFER.value,
        ApplicationStatus.REJECTED.value,
    }
)
REPLIED_PIPELINE_STATUSES = frozenset(
    {
        ApplicationStatus.REPLIED.value,
        ApplicationStatus.INTERVIEW.value,
        ApplicationStatus.OFFER.value,
    }
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ProposalActionType(StrEnum):
    ADD_PREFERRED_KEYWORD = "add_preferred_keyword"
    REMOVE_PREFERRED_KEYWORD = "remove_preferred_keyword"
    ADD_DEALBREAKER = "add_dealbreaker"
    REMOVE_DEALBREAKER = "remove_dealbreaker"
    UPDATE_SALARY_MIN = "update_salary_min"
    DISABLE_INGESTOR = "disable_ingestor"


class ProposalStatus(StrEnum):
    PENDING = "pending"
    APPLIED = "applied"
    REJECTED = "rejected"


class TelegramInlineButton(StrictModel):
    text: str = Field(min_length=1)
    callback_data: str = Field(min_length=1, max_length=64)


class LlmProposalDraft(StrictModel):
    action_type: ProposalActionType
    target_track_id: TrackSlug | None = None
    target_ingestor_id: TrackSlug | None = None
    value: str | float
    title: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    evidence_summary: str = ""


class OptimizerLlmResponse(StrictModel):
    summary: str = Field(min_length=1)
    proposals: list[LlmProposalDraft] = Field(default_factory=list)


class OptimizationProposal(StrictModel):
    proposal_id: str = Field(pattern=r"^[A-Za-z0-9_-]{4,32}$")
    action_type: ProposalActionType
    target_track_id: TrackSlug | None = None
    target_ingestor_id: TrackSlug | None = None
    value: str | float
    title: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    evidence_summary: str = ""
    status: ProposalStatus = ProposalStatus.PENDING
    created_at: datetime = Field(default_factory=_utc_now)
    resolved_at: datetime | None = None
    inline_buttons: list[TelegramInlineButton] = Field(default_factory=list)


class TrackMetrics(StrictModel):
    track_id: TrackSlug
    display_name: str
    enabled: bool
    total_evaluated: int = 0
    prefilter_passed: int = 0
    scored_count: int = 0
    grade_counts: dict[str, int] = Field(default_factory=dict)
    application_counts: dict[str, int] = Field(default_factory=dict)
    reply_rate: float | None = None
    top_missing_keywords: list[tuple[str, int]] = Field(default_factory=list)


class IngestorMetrics(StrictModel):
    ingestor_id: str
    ingestor_type: str
    enabled: bool
    last_status: str | None = None
    consecutive_errors: int = 0
    total_runs: int = 0
    items_fetched: int = 0
    items_new: int = 0


class OptimizationMetricsSnapshot(StrictModel):
    generated_at: datetime = Field(default_factory=_utc_now)
    total_jobs: int = 0
    tracks: list[TrackMetrics] = Field(default_factory=list)
    ingestors: list[IngestorMetrics] = Field(default_factory=list)


class OptimizerReport(StrictModel):
    generated_at: datetime = Field(default_factory=_utc_now)
    model_used: str
    summary: str
    metrics: OptimizationMetricsSnapshot
    proposals: list[OptimizationProposal] = Field(default_factory=list)
    telegram_message: str


def proposals_store_path(data_dir: Path, *, user_id: str | None = None) -> Path:
    if user_id:
        return data_dir / "hermes" / user_id / "proposals.json"
    return data_dir / PROPOSALS_RELPATH


def _bundle_proposals_user_id(bundle: RuntimeBundle) -> str | None:
    return bundle.user.user_id if bundle.user_dir is not None else None


def load_proposals(data_dir: Path, *, user_id: str | None = None) -> list[OptimizationProposal]:
    path = proposals_store_path(data_dir, user_id=user_id)
    if not path.is_file():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        return []
    return [OptimizationProposal.model_validate(item) for item in raw]


def save_proposals(
    data_dir: Path,
    proposals: list[OptimizationProposal],
    *,
    user_id: str | None = None,
) -> Path:
    path = proposals_store_path(data_dir, user_id=user_id)
    serialized = json.dumps(
        [item.model_dump(mode="json") for item in proposals],
        ensure_ascii=False,
        indent=2,
    )
    atomic_write_text(path, serialized + "\n")
    return path


def collect_optimization_metrics(bundle: RuntimeBundle) -> OptimizationMetricsSnapshot:
    """Aggregate real SQLite conversion, missing-keyword, and ingestor metrics for 0..N tracks."""
    scraper_health = get_scraper_health(bundle)
    ingestor_metrics = [
        IngestorMetrics(
            ingestor_id=item.ingestor_id,
            ingestor_type=item.ingestor_type,
            enabled=item.enabled,
            last_status=item.last_status.value if item.last_status else None,
            consecutive_errors=item.consecutive_errors,
            total_runs=item.total_runs,
            items_fetched=item.items_fetched,
            items_new=item.items_new,
        )
        for item in scraper_health.ingestors
    ]

    if not bundle.tracks:
        return OptimizationMetricsSnapshot(
            total_jobs=scraper_health.total_jobs,
            tracks=[],
            ingestors=ingestor_metrics,
        )

    user_id = bundle.user.user_id
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        match_rows = conn.execute(
            """
            SELECT track_id, prefilter_passed, score_grade, scored_at, ats_keywords_missing_json
            FROM job_matches
            WHERE user_id = ?;
            """,
            (user_id,),
        ).fetchall()
        app_rows = conn.execute(
            "SELECT track_id, status FROM applications WHERE user_id = ?;",
            (user_id,),
        ).fetchall()
    finally:
        conn.close()

    matches_by_track: dict[str, list[Any]] = {}
    for row in match_rows:
        matches_by_track.setdefault(str(row["track_id"]), []).append(row)

    apps_by_track: dict[str, Counter[str]] = {}
    for row in app_rows:
        apps_by_track.setdefault(str(row["track_id"]), Counter())[str(row["status"])] += 1

    track_metrics: list[TrackMetrics] = []
    for track_id in sorted(bundle.tracks):
        track = bundle.tracks[track_id]
        t_matches = matches_by_track.get(track_id, [])
        grade_counts = {grade.value: 0 for grade in ScoreGrade}
        missing_counter: Counter[str] = Counter()
        prefilter_passed = 0
        scored_count = 0

        for row in t_matches:
            if row["prefilter_passed"]:
                prefilter_passed += 1
            if row["scored_at"] is not None:
                scored_count += 1
                grade = str(row["score_grade"] or "")
                if grade in grade_counts:
                    grade_counts[grade] += 1
                try:
                    missing = json.loads(row["ats_keywords_missing_json"] or "[]")
                except json.JSONDecodeError:
                    missing = []
                if isinstance(missing, list):
                    for kw in missing:
                        cleaned = str(kw).strip()
                        if cleaned:
                            missing_counter[cleaned] += 1

        app_counts = dict(apps_by_track.get(track_id, Counter()))
        applied_total = sum(app_counts.get(st, 0) for st in APPLIED_PIPELINE_STATUSES)
        replied_total = sum(app_counts.get(st, 0) for st in REPLIED_PIPELINE_STATUSES)
        reply_rate = round(replied_total / applied_total, 4) if applied_total > 0 else None

        track_metrics.append(
            TrackMetrics(
                track_id=track.track_id,
                display_name=track.display_name or track.track_id,
                enabled=track.enabled,
                total_evaluated=len(t_matches),
                prefilter_passed=prefilter_passed,
                scored_count=scored_count,
                grade_counts=grade_counts,
                application_counts=app_counts,
                reply_rate=reply_rate,
                top_missing_keywords=missing_counter.most_common(8),
            )
        )

    return OptimizationMetricsSnapshot(
        total_jobs=scraper_health.total_jobs,
        tracks=track_metrics,
        ingestors=ingestor_metrics,
    )


def _deterministic_proposal_id(draft: LlmProposalDraft) -> str:
    seed = json.dumps(
        {
            "action": draft.action_type.value,
            "track": draft.target_track_id,
            "ingestor": draft.target_ingestor_id,
            "value": str(draft.value).strip().lower(),
        },
        sort_keys=True,
    )
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
    return f"prop_{digest}"


def _build_inline_buttons(proposal_id: str) -> list[TelegramInlineButton]:
    return [
        TelegramInlineButton(text="Aprobar cambio", callback_data=f"opt:approve:{proposal_id}"),
        TelegramInlineButton(text="Rechazar", callback_data=f"opt:reject:{proposal_id}"),
    ]


def _mock_generate_drafts(
    bundle: RuntimeBundle,
    metrics: OptimizationMetricsSnapshot,
) -> OptimizerLlmResponse:
    drafts: list[LlmProposalDraft] = []

    for tm in metrics.tracks:
        track = bundle.tracks.get(tm.track_id)
        if track is None or not track.enabled:
            continue
        scoped_facts = filter_facts_for_track(bundle.master_facts, track)
        verified_skills = {
            item.strip().lower(): item.strip()
            for group in scoped_facts.skills
            for item in group.items
            if item.strip()
        }
        existing_keywords = {
            kw.strip().lower() for kw in (*track.required_keywords, *track.preferred_keywords)
        }
        for missing_kw, count in tm.top_missing_keywords:
            norm = missing_kw.strip().lower()
            if count >= 2 and norm in verified_skills and norm not in existing_keywords:
                canonical = verified_skills[norm]
                drafts.append(
                    LlmProposalDraft(
                        action_type=ProposalActionType.ADD_PREFERRED_KEYWORD,
                        target_track_id=track.track_id,
                        target_ingestor_id=None,
                        value=canonical,
                        title=f"Agregar keyword preferida '{canonical}' a {track.track_id}",
                        rationale=(
                            f"La skill verificada '{canonical}' aparece como faltante en {count} "
                            f"ofertas evaluadas del perfil '{track.track_id}'."
                        ),
                        evidence_summary=(
                            f"Verificada en master_facts y repetida en {count} ofertas."
                        ),
                    )
                )
                break

    for im in metrics.ingestors:
        if im.enabled and im.consecutive_errors >= 2:
            drafts.append(
                LlmProposalDraft(
                    action_type=ProposalActionType.DISABLE_INGESTOR,
                    target_track_id=None,
                    target_ingestor_id=im.ingestor_id,
                    value=im.ingestor_id,
                    title=f"Pausar conector con fallos '{im.ingestor_id}'",
                    rationale=(
                        f"El conector '{im.ingestor_id}' acumula {im.consecutive_errors} "
                        "errores consecutivos."
                    ),
                    evidence_summary=f"last_status={im.last_status}, runs={im.total_runs}",
                )
            )

    if not metrics.tracks:
        summary = (
            "Todavía hay 0 perfiles configurados. Iniciá el onboarding por Telegram "
            "para crear tu primer perfil y empezar a medir métricas."
        )
    elif drafts:
        summary = f"Se generaron {len(drafts)} recomendaciones basadas en métricas reales."
    else:
        summary = "Sin cambios sugeridos: los perfiles y conectores actuales lucen estables."

    return OptimizerLlmResponse(summary=summary, proposals=drafts)


def _validate_draft_targets(
    draft: LlmProposalDraft,
    bundle: RuntimeBundle,
) -> bool:
    if draft.action_type == ProposalActionType.DISABLE_INGESTOR:
        ing_ids = {ing.id for ing in bundle.config.ingestors}
        return draft.target_ingestor_id is not None and draft.target_ingestor_id in ing_ids
    return draft.target_track_id is not None and draft.target_track_id in bundle.tracks


def format_optimizer_telegram_message(
    summary: str,
    proposals: list[OptimizationProposal],
    metrics: OptimizationMetricsSnapshot,
) -> str:
    """Render a clean, PII-free Telegram summary for the Career Optimizer."""
    lines = [
        "Career Optimizer — Resumen de métricas",
        f"Ofertas totales: {metrics.total_jobs} | Perfiles activos: "
        f"{sum(1 for t in metrics.tracks if t.enabled)}/{len(metrics.tracks)}",
        "",
        summary,
    ]
    if proposals:
        lines.append("")
        lines.append("Propuestas pendientes de tu aprobación:")
        for idx, prop in enumerate(proposals, start=1):
            lines.append(f"{idx}. {prop.title}")
            lines.append(f"   Motivo: {prop.rationale}")
            lines.append(f"   ID: {prop.proposal_id}")
    return "\n".join(lines)


def generate_optimization_proposals(
    bundle: RuntimeBundle,
    *,
    client: HermesClient | None = None,
    respect_exclusion_windows: bool = True,
    now_utc: datetime | None = None,
) -> OptimizerReport:
    """Run Career Optimizer using ModelTaskRole.OPTIMIZER (or mock) and persist proposals."""
    active_client = client or HermesClient.from_bundle(bundle)
    model_used = active_client.resolve_model(ModelTaskRole.OPTIMIZER)
    metrics = collect_optimization_metrics(bundle)

    if (not bundle.tracks and not metrics.ingestors) or active_client.effective_provider == "mock":
        llm_out = _mock_generate_drafts(bundle, metrics)
    else:
        skill_text = load_production_skill("career-optimizer", active_client.skills_dir)
        context = {
            "metrics": metrics.model_dump(mode="json"),
            "tracks": {
                tid: track.model_dump(mode="json") for tid, track in sorted(bundle.tracks.items())
            },
            "verified_skills": [
                group.model_dump(mode="json") for group in bundle.master_facts.skills
            ],
            "ingestors": [
                {"id": ing.id, "type": ing.type, "enabled": ing.enabled}
                for ing in bundle.config.ingestors
            ],
        }
        prompt = (
            f"{skill_text}\n\n"
            "## Contexto de métricas reales (JSON libre de PII)\n"
            f"```json\n{json.dumps(context, ensure_ascii=False, indent=2)}\n```\n"
        )
        raw_out = active_client.run_json_task(
            ModelTaskRole.OPTIMIZER,
            prompt,
            respect_exclusion_windows=respect_exclusion_windows,
            now_utc=now_utc,
        )
        llm_out = OptimizerLlmResponse.model_validate(raw_out)

    store_user_id = _bundle_proposals_user_id(bundle)
    existing = load_proposals(bundle.env.jobhunter_data_dir, user_id=store_user_id)
    by_id = {item.proposal_id: item for item in existing}
    generated: list[OptimizationProposal] = []
    created_at = _utc_now()

    for draft in llm_out.proposals:
        if not _validate_draft_targets(draft, bundle):
            continue
        pid = _deterministic_proposal_id(draft)
        proposal = OptimizationProposal(
            proposal_id=pid,
            action_type=draft.action_type,
            target_track_id=draft.target_track_id,
            target_ingestor_id=draft.target_ingestor_id,
            value=draft.value,
            title=draft.title,
            rationale=draft.rationale,
            evidence_summary=draft.evidence_summary,
            status=ProposalStatus.PENDING,
            created_at=created_at,
            inline_buttons=_build_inline_buttons(pid),
        )
        by_id[pid] = proposal
        generated.append(proposal)

    if generated:
        save_proposals(
            bundle.env.jobhunter_data_dir,
            list(by_id.values()),
            user_id=store_user_id,
        )

    telegram_message = format_optimizer_telegram_message(llm_out.summary, generated, metrics)
    return OptimizerReport(
        generated_at=created_at,
        model_used=model_used,
        summary=llm_out.summary,
        metrics=metrics,
        proposals=generated,
        telegram_message=telegram_message,
    )


def _apply_track_proposal(bundle: RuntimeBundle, proposal: OptimizationProposal) -> None:
    tracks_dir = bundle.resolved_tracks_dir
    tracks = load_tracks(tracks_dir)
    if proposal.target_track_id is None or proposal.target_track_id not in tracks:
        msg = f"Target track {proposal.target_track_id!r} not found."
        raise KeyError(msg)

    track_data = tracks[proposal.target_track_id].model_dump(mode="json")
    action = proposal.action_type

    if action == ProposalActionType.ADD_PREFERRED_KEYWORD:
        kw = str(proposal.value).strip()
        current: list[str] = list(track_data["preferred_keywords"])
        if kw and kw.lower() not in {c.lower() for c in current}:
            current.append(kw)
        track_data["preferred_keywords"] = current
    elif action == ProposalActionType.REMOVE_PREFERRED_KEYWORD:
        needle = str(proposal.value).strip().lower()
        track_data["preferred_keywords"] = [
            c for c in track_data["preferred_keywords"] if c.strip().lower() != needle
        ]
    elif action == ProposalActionType.ADD_DEALBREAKER:
        db_kw = str(proposal.value).strip()
        current_db: list[str] = list(track_data["dealbreakers"])
        if db_kw and db_kw.lower() not in {c.lower() for c in current_db}:
            current_db.append(db_kw)
        track_data["dealbreakers"] = current_db
    elif action == ProposalActionType.REMOVE_DEALBREAKER:
        needle = str(proposal.value).strip().lower()
        track_data["dealbreakers"] = [
            c for c in track_data["dealbreakers"] if c.strip().lower() != needle
        ]
    elif action == ProposalActionType.UPDATE_SALARY_MIN:
        new_min = float(proposal.value)
        track_data["salary_expectation"]["min"] = new_min
    else:
        msg = f"Unsupported track proposal action: {action.value}"
        raise ValueError(msg)

    save_track_profile_yaml(
        track_data,
        tracks_dir,
        db_path=bundle.env.jobhunter_db_path,
        user_id=bundle.user.user_id,
    )


def _apply_ingestor_proposal(bundle: RuntimeBundle, proposal: OptimizationProposal) -> None:
    config_path = bundle.env.jobhunter_config_path
    cfg = load_app_config(config_path)
    cfg_data = cfg.model_dump(mode="json")
    matched = False
    for ing in cfg_data["ingestors"]:
        if ing["id"] == proposal.target_ingestor_id:
            ing["enabled"] = False
            matched = True
            break
    if not matched:
        msg = f"Target ingestor {proposal.target_ingestor_id!r} not found in config.yaml."
        raise KeyError(msg)
    save_app_config_yaml(cfg_data, config_path)


def resolve_proposal_decision(
    bundle: RuntimeBundle,
    *,
    callback_data: str,
    actor_user_id: str | int | None,
) -> OptimizationProposal:
    """Validate Telegram owner fail-closed and apply or reject a stored optimizer proposal."""
    assert_telegram_owner(actor_user_id, bundle.env.telegram_owner_user_id)
    parsed = parse_proposal_callback(callback_data)

    store_user_id = _bundle_proposals_user_id(bundle)
    proposals = load_proposals(bundle.env.jobhunter_data_dir, user_id=store_user_id)
    target_index: int | None = None
    for idx, item in enumerate(proposals):
        if item.proposal_id == parsed.proposal_id:
            target_index = idx
            break
    if target_index is None:
        msg = f"Unknown proposal_id: {parsed.proposal_id!r}"
        raise KeyError(msg)

    target = proposals[target_index]
    if target.status != ProposalStatus.PENDING:
        msg = f"Proposal {target.proposal_id!r} is already resolved ({target.status.value})."
        raise ValueError(msg)

    resolved_at = _utc_now()
    if parsed.action == "reject":
        updated = target.model_copy(
            update={"status": ProposalStatus.REJECTED, "resolved_at": resolved_at}
        )
    else:
        if target.action_type == ProposalActionType.DISABLE_INGESTOR:
            _apply_ingestor_proposal(bundle, target)
        else:
            _apply_track_proposal(bundle, target)
        updated = target.model_copy(
            update={"status": ProposalStatus.APPLIED, "resolved_at": resolved_at}
        )

    proposals[target_index] = updated
    save_proposals(bundle.env.jobhunter_data_dir, proposals, user_id=store_user_id)
    return updated
