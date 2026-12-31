"""SQLite WAL queries and service operations for the FastAPI operational plane."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from app.backend.api.schemas import (
    ApplicationsListResponse,
    ApplicationSummaryView,
    ApplicationUpdateRequest,
    BatchScoreResponse,
    CleanupRequest,
    CleanupResponse,
    EnrichJobResponse,
    IngestorHealthItem,
    JobDetailResponse,
    JobListItem,
    JobsListResponse,
    JobSummaryView,
    KanbanApplicationItem,
    LocationPresetView,
    ManualOfferRequest,
    MasterFactsUpdateRequest,
    PrepareCvResponse,
    QaViolationView,
    RejectJobResponse,
    ScraperHealthResponse,
    TrackMatchView,
    TrackScoringConfigView,
    TrackScoringUpdateRequest,
    TrackScoringUpdateResponse,
    TracksListResponse,
    TrackSummary,
    UsersListResponse,
    UserSummary,
    UserUpdateRequest,
)
from app.backend.cv_engine.rendercv_runner import (
    prepare_tailored_cv_for_job,
    render_template_preview_pdf,
)
from app.backend.ingestors import IngestorRegistry
from app.backend.ingestors.enrichment import enrich_job_description_in_db
from app.backend.llm.hermes_client import HermesClient, row_to_job_offer, score_pending_matches
from app.backend.pipeline import (
    add_manual_offer,
    clean_expired_jobs,
    recalculate_lexical_scores,
    recalculate_lexical_scores_for_job,
    reject_job_permanently,
    sync_tracks_to_db,
)
from app.backend.prefilter import evaluate_offer_for_track
from app.hermes.profiles import (
    assign_missing_evidence_ids,
    save_master_facts_yaml,
    save_track_profile_yaml,
    save_user_profile_yaml,
)
from app.shared.config import (
    EnvSettings,
    PiiSettings,
    RuntimeBundle,
    list_user_profiles,
    load_pii_for_user,
    load_runtime_bundle,
    load_user_bundle,
    load_user_contact,
    save_user_contact,
)
from app.shared.contracts import (
    ApplicationStatus,
    CvLanguageOption,
    LexicalMatchBreakdown,
    MasterFacts,
    ScoreGrade,
    ScraperRunStatus,
    SocialNetworkEntry,
    TrackProfile,
    UserContactProfile,
    UserProfile,
    WorkMode,
)
from app.shared.db import init_db, write_transaction
from app.shared.locations import canonicalize_locations, list_location_presets


def _parse_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    parsed = datetime.fromisoformat(normalized)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _require_dt(raw: str | None) -> datetime:
    parsed = _parse_dt(raw)
    return parsed if parsed is not None else datetime.now(UTC)


def _parse_str_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(loaded, list):
        return []
    return [str(item) for item in loaded]


def _parse_str_dict(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(loaded, dict):
        return {}
    return {str(k): str(v) for k, v in loaded.items()}


def _parse_lexical_breakdown(raw: str | None) -> LexicalMatchBreakdown | None:
    if not raw:
        return None
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(loaded, dict) or not loaded:
        return None
    try:
        return LexicalMatchBreakdown.model_validate(loaded)
    except Exception:  # noqa: BLE001
        return None


def resolve_safe_cv_pdf_path(raw_path: str | None, data_dir: Path) -> Path | None:
    """Resolve a stored CV PDF path only if it stays inside jobhunter_data_dir and exists."""
    if not raw_path or not raw_path.strip():
        return None
    candidate = Path(raw_path).resolve()
    root = data_dir.resolve()
    if not candidate.is_relative_to(root):
        return None
    if not candidate.is_file():
        return None
    return candidate


def _row_to_job_summary(row: sqlite3.Row, *, prefix: str = "") -> JobSummaryView:
    work_mode_raw = row[f"{prefix}work_mode"]
    return JobSummaryView(
        id=int(row[f"{prefix}id"]),
        source_id=str(row[f"{prefix}source_id"]),
        external_id=str(row[f"{prefix}external_id"]),
        title=str(row[f"{prefix}title"]),
        company=str(row[f"{prefix}company"]),
        url=str(row[f"{prefix}url"]),
        location=row[f"{prefix}location"],
        work_mode=WorkMode(work_mode_raw) if work_mode_raw else None,
        salary_min=row[f"{prefix}salary_min"],
        salary_max=row[f"{prefix}salary_max"],
        currency=row[f"{prefix}currency"],
        published_at=_parse_dt(row[f"{prefix}published_at"]),
        ingested_at=_require_dt(row[f"{prefix}ingested_at"]),
    )


def _row_to_match_view(row: sqlite3.Row, *, prefix: str = "") -> TrackMatchView | None:
    track_val = row[f"{prefix}track_id"]
    if track_val is None:
        return None
    grade_raw = row[f"{prefix}score_grade"]
    return TrackMatchView(
        job_id=int(row[f"{prefix}job_id"]),
        track_id=str(track_val),
        prefilter_passed=bool(row[f"{prefix}prefilter_passed"]),
        lexical_score=row[f"{prefix}lexical_score"],
        lexical_breakdown=_parse_lexical_breakdown(row[f"{prefix}lexical_breakdown_json"]),
        score_grade=ScoreGrade(grade_raw) if grade_raw else None,
        score_numeric=row[f"{prefix}score_numeric"],
        ats_keywords_matched=_parse_str_list(row[f"{prefix}ats_keywords_matched_json"]),
        ats_keywords_missing=_parse_str_list(row[f"{prefix}ats_keywords_missing_json"]),
        rationale=row[f"{prefix}rationale"],
        scored_at=_parse_dt(row[f"{prefix}scored_at"]),
    )


def _extract_contact_email(raw_payload_json: str | None) -> str | None:
    if not raw_payload_json:
        return None
    try:
        loaded = json.loads(raw_payload_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(loaded, dict):
        return None
    raw_email = loaded.get("contact_email")
    if isinstance(raw_email, str) and raw_email.strip():
        return raw_email.strip()
    return None


def _effective_cv_enabled(user: UserProfile, track: TrackProfile) -> bool:
    return track.cv_enabled if track.cv_enabled is not None else user.cv_enabled


def _parse_cv_qa_warnings(
    raw: str | None,
    valid_langs: set[str],
    has_pdf: bool,
) -> dict[str, list[QaViolationView]]:
    if not raw or not has_pdf:
        return {}
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(loaded, dict):
        return {}
    result: dict[str, list[QaViolationView]] = {}
    for lang_key, items in loaded.items():
        lang = str(lang_key)
        if valid_langs and lang not in valid_langs:
            continue
        if not isinstance(items, list):
            continue
        parsed_items: list[QaViolationView] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                parsed_items.append(QaViolationView.model_validate(item))
            except Exception:  # noqa: BLE001
                continue
        if parsed_items:
            result[lang] = parsed_items
    return result


def _row_to_application_view(
    row: sqlite3.Row,
    *,
    data_dir: Path,
    prefix: str = "",
    url_prefix: str = "/api",
) -> ApplicationSummaryView | None:
    status_raw = row[f"{prefix}status"]
    if status_raw is None:
        return None
    job_id = int(row[f"{prefix}job_id"])
    track_id = str(row[f"{prefix}track_id"])
    safe_pdf = resolve_safe_cv_pdf_path(row[f"{prefix}cv_pdf_path"], data_dir)
    row_keys = set(row.keys())
    variants_col = f"{prefix}cv_variants_json"
    raw_variants = row[variants_col] if variants_col in row_keys else None
    cv_variants: dict[str, str] = {}
    for lang, raw_path in _parse_str_dict(raw_variants).items():
        if resolve_safe_cv_pdf_path(raw_path, data_dir) is not None:
            cv_variants[lang] = f"{url_prefix}/jobs/{job_id}/tracks/{track_id}/cv.pdf?lang={lang}"
    has_pdf = safe_pdf is not None or bool(cv_variants)
    warnings_col = f"{prefix}cv_qa_warnings_json"
    raw_warnings = row[warnings_col] if warnings_col in row_keys else None
    cv_qa_warnings = _parse_cv_qa_warnings(raw_warnings, set(cv_variants.keys()), has_pdf)
    return ApplicationSummaryView(
        job_id=job_id,
        track_id=track_id,
        status=ApplicationStatus(status_raw),
        has_cv_pdf=has_pdf,
        cv_download_url=(
            f"{url_prefix}/jobs/{job_id}/tracks/{track_id}/cv.pdf" if has_pdf else None
        ),
        cv_variants=cv_variants,
        cv_qa_warnings=cv_qa_warnings,
        form_answers=_parse_str_dict(row[f"{prefix}form_answers_json"]),
        notes=row[f"{prefix}notes"],
        applied_at=_parse_dt(row[f"{prefix}applied_at"]),
        updated_at=_require_dt(row[f"{prefix}updated_at"]),
    )


def _load_user_db_counts(
    db_path: Path,
) -> tuple[dict[str, int], dict[str, int]]:
    conn = init_db(db_path)
    try:
        match_counts = {
            str(row["user_id"]): int(row["matched_count"] or 0)
            for row in conn.execute(
                """
                SELECT
                    user_id,
                    SUM(CASE WHEN prefilter_passed = 1 THEN 1 ELSE 0 END) AS matched_count
                FROM job_matches
                GROUP BY user_id;
                """
            ).fetchall()
        }
        app_counts = {
            str(row["user_id"]): int(row["apps_count"] or 0)
            for row in conn.execute(
                "SELECT user_id, COUNT(*) AS apps_count FROM applications GROUP BY user_id;"
            ).fetchall()
        }
    finally:
        conn.close()
    return match_counts, app_counts


def _build_user_summary(
    user: UserProfile,
    tracks: dict[str, TrackProfile],
    *,
    matched_jobs_count: int,
    applications_count: int,
) -> UserSummary:
    return UserSummary(
        user_id=user.user_id,
        display_name=user.display_name,
        cv_enabled=user.cv_enabled,
        default_max_active_days=user.default_max_active_days,
        tracks_count=len(tracks),
        active_tracks_count=sum(1 for t in tracks.values() if t.enabled),
        matched_jobs_count=matched_jobs_count,
        applications_count=applications_count,
    )


def list_users(env: EnvSettings) -> UsersListResponse:
    """List 0..N configured users with dynamic track, match, and application counts."""
    discovered = list_user_profiles(env)
    bundles: list[RuntimeBundle] = []
    if discovered:
        for profile in discovered:
            bundles.append(load_user_bundle(env, user_id=profile.user_id))
    else:
        legacy = load_runtime_bundle(env)
        if legacy.tracks:
            bundles.append(legacy)

    if not bundles:
        return UsersListResponse(users=[])

    match_counts, app_counts = _load_user_db_counts(env.jobhunter_db_path)
    summaries = [
        _build_user_summary(
            b.user,
            b.tracks,
            matched_jobs_count=match_counts.get(b.user.user_id, 0),
            applications_count=app_counts.get(b.user.user_id, 0),
        )
        for b in bundles
    ]
    return UsersListResponse(users=summaries)


def update_user_profile(
    env: EnvSettings,
    *,
    user_id: str,
    update: UserUpdateRequest,
) -> UserSummary:
    """Validate (anti-PII), atomically update user.yaml + SQLite, and return UserSummary."""
    bundle = load_user_bundle(env, user_id=user_id)
    changes: dict[str, Any] = {}
    if update.display_name is not None:
        cleaned_name = update.display_name.strip()
        if not cleaned_name:
            msg = "display_name cannot be empty"
            raise ValueError(msg)
        changes["display_name"] = cleaned_name
    if update.cv_enabled is not None:
        changes["cv_enabled"] = update.cv_enabled
    if update.default_max_active_days is not None:
        changes["default_max_active_days"] = update.default_max_active_days

    merged = bundle.user.model_copy(update=changes)
    users_dir = (
        bundle.user_dir.parent if bundle.user_dir is not None else env.jobhunter_data_dir / "users"
    )
    saved, _ = save_user_profile_yaml(
        merged.model_dump(mode="json"),
        users_dir,
        db_path=env.jobhunter_db_path,
    )
    match_counts, app_counts = _load_user_db_counts(env.jobhunter_db_path)
    return _build_user_summary(
        saved,
        bundle.tracks,
        matched_jobs_count=match_counts.get(saved.user_id, 0),
        applications_count=app_counts.get(saved.user_id, 0),
    )


def get_scraper_health(bundle: RuntimeBundle) -> ScraperHealthResponse:
    """Summarize configured ingestors and latest scraper_runs for Uptime Kuma v2."""
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        total_jobs_row = conn.execute("SELECT COUNT(*) AS total FROM jobs;").fetchone()
        total_jobs = int(total_jobs_row["total"]) if total_jobs_row else 0
        run_rows = conn.execute(
            """
            SELECT ingestor_id, status, started_at, finished_at,
                   items_fetched, items_new, error_message
            FROM scraper_runs
            ORDER BY started_at DESC, id DESC;
            """
        ).fetchall()
    finally:
        conn.close()

    runs_by_id: dict[str, list[sqlite3.Row]] = {}
    for row in run_rows:
        runs_by_id.setdefault(str(row["ingestor_id"]), []).append(row)

    configured_ids: set[str] = set()
    items: list[IngestorHealthItem] = []

    def _build_item(ing_id: str, ing_type: str, enabled: bool) -> IngestorHealthItem:
        history = runs_by_id.get(ing_id, [])
        if not history:
            return IngestorHealthItem(
                ingestor_id=ing_id,
                ingestor_type=ing_type,
                enabled=enabled,
            )
        latest = history[0]
        consecutive_errors = 0
        for entry in history:
            if entry["status"] == ScraperRunStatus.ERROR.value:
                consecutive_errors += 1
            else:
                break
        return IngestorHealthItem(
            ingestor_id=ing_id,
            ingestor_type=ing_type,
            enabled=enabled,
            last_status=ScraperRunStatus(str(latest["status"])),
            last_started_at=_parse_dt(latest["started_at"]),
            last_finished_at=_parse_dt(latest["finished_at"]),
            items_fetched=int(latest["items_fetched"] or 0),
            items_new=int(latest["items_new"] or 0),
            error_message=latest["error_message"],
            consecutive_errors=consecutive_errors,
            total_runs=len(history),
        )

    for cfg in bundle.config.ingestors:
        configured_ids.add(cfg.id)
        if cfg.type == "imap_eml" and not cfg.enabled:
            continue
        items.append(_build_item(cfg.id, cfg.type, cfg.enabled))

    for extra_id in sorted(runs_by_id.keys() - configured_ids):
        items.append(_build_item(extra_id, "recorded", True))

    has_failing_enabled = any(
        item.enabled and item.last_status == ScraperRunStatus.ERROR for item in items
    )
    total_recorded_runs = sum(item.total_runs for item in items)

    status: Literal["ok", "idle", "degraded"]
    if has_failing_enabled:
        status = "degraded"
        healthy = False
    elif total_recorded_runs == 0:
        status = "idle"
        healthy = True
    else:
        status = "ok"
        healthy = True

    active_tracks = sum(1 for track in bundle.tracks.values() if track.enabled)
    return ScraperHealthResponse(
        status=status,
        healthy=healthy,
        active_tracks=active_tracks,
        total_jobs=total_jobs,
        ingestors=items,
    )


def list_track_summaries(bundle: RuntimeBundle) -> TracksListResponse:
    """List 0..N dynamically configured tracks enriched with SQLite match/application counts."""
    if not bundle.tracks:
        return TracksListResponse(tracks=[])

    user_id = bundle.user.user_id
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        match_counts = {
            str(row["track_id"]): row
            for row in conn.execute(
                """
                SELECT
                    track_id,
                    SUM(CASE WHEN prefilter_passed = 1 THEN 1 ELSE 0 END) AS matched_count,
                    SUM(CASE WHEN scored_at IS NOT NULL THEN 1 ELSE 0 END) AS scored_count,
                    SUM(
                        CASE WHEN prefilter_passed = 1 AND scored_at IS NULL THEN 1 ELSE 0 END
                    ) AS pending_count
                FROM job_matches
                WHERE user_id = ?
                GROUP BY track_id;
                """,
                (user_id,),
            ).fetchall()
        }
        app_counts = {
            str(row["track_id"]): int(row["apps_count"])
            for row in conn.execute(
                "SELECT track_id, COUNT(*) AS apps_count FROM applications "
                "WHERE user_id = ? GROUP BY track_id;",
                (user_id,),
            ).fetchall()
        }
    finally:
        conn.close()

    summaries: list[TrackSummary] = []
    for track_id in sorted(bundle.tracks):
        track = bundle.tracks[track_id]
        m_row = match_counts.get(track_id)
        summaries.append(
            TrackSummary(
                track_id=track.track_id,
                display_name=track.display_name or track.track_id,
                color=track.color,
                purpose=track.purpose,
                enabled=track.enabled,
                is_default=track.is_default,
                cv_enabled=track.cv_enabled,
                effective_cv_enabled=_effective_cv_enabled(bundle.user, track),
                experience_level=track.experience_level,
                ingestors=list(track.ingestors),
                target_roles=list(track.target_roles),
                locations=list(track.locations),
                work_modes=list(track.work_modes),
                salary_expectation=track.salary_expectation,
                availability=track.availability,
                cv_settings=track.cv_settings,
                matched_jobs_count=int(m_row["matched_count"] or 0) if m_row else 0,
                scored_jobs_count=int(m_row["scored_count"] or 0) if m_row else 0,
                pending_score_count=int(m_row["pending_count"] or 0) if m_row else 0,
                applications_count=app_counts.get(track_id, 0),
            )
        )
    return TracksListResponse(tracks=summaries)


_JOB_SELECT_COLUMNS = """
    j.id AS j_id,
    j.source_id AS j_source_id,
    j.external_id AS j_external_id,
    j.title AS j_title,
    j.company AS j_company,
    j.url AS j_url,
    j.location AS j_location,
    j.work_mode AS j_work_mode,
    j.salary_min AS j_salary_min,
    j.salary_max AS j_salary_max,
    j.currency AS j_currency,
    j.published_at AS j_published_at,
    j.ingested_at AS j_ingested_at
"""

_MATCH_SELECT_COLUMNS = """
    jm.job_id AS m_job_id,
    jm.track_id AS m_track_id,
    jm.prefilter_passed AS m_prefilter_passed,
    jm.lexical_score AS m_lexical_score,
    jm.lexical_breakdown_json AS m_lexical_breakdown_json,
    jm.score_grade AS m_score_grade,
    jm.score_numeric AS m_score_numeric,
    jm.ats_keywords_matched_json AS m_ats_keywords_matched_json,
    jm.ats_keywords_missing_json AS m_ats_keywords_missing_json,
    jm.rationale AS m_rationale,
    jm.scored_at AS m_scored_at
"""

_APP_SELECT_COLUMNS = """
    a.job_id AS a_job_id,
    a.track_id AS a_track_id,
    a.status AS a_status,
    a.cv_pdf_path AS a_cv_pdf_path,
    a.cv_variants_json AS a_cv_variants_json,
    a.cv_qa_warnings_json AS a_cv_qa_warnings_json,
    a.form_answers_json AS a_form_answers_json,
    a.notes AS a_notes,
    a.applied_at AS a_applied_at,
    a.updated_at AS a_updated_at
"""


_EXCLUDED_APPLIED_STATUSES: tuple[str, ...] = (
    ApplicationStatus.APPLIED.value,
    ApplicationStatus.REPLIED.value,
    ApplicationStatus.INTERVIEW.value,
    ApplicationStatus.OFFER.value,
    ApplicationStatus.REJECTED.value,
    ApplicationStatus.ARCHIVED.value,
)


def _resolve_new_offer_cutoff(conn: sqlite3.Connection, user_id: str) -> datetime:
    """Return latest successful/running scraper_runs.started_at for user (or 24h fallback)."""
    row = conn.execute(
        """
        SELECT started_at
        FROM scraper_runs
        WHERE (user_id = ? OR (? = 'default' AND user_id IS NULL))
          AND status IN (?, ?)
        ORDER BY julianday(started_at) DESC, id DESC
        LIMIT 1;
        """,
        (
            user_id,
            user_id,
            ScraperRunStatus.SUCCESS.value,
            ScraperRunStatus.RUNNING.value,
        ),
    ).fetchone()
    if row is not None:
        parsed = _parse_dt(row["started_at"])
        if parsed is not None:
            return parsed
    return datetime.now(UTC) - timedelta(hours=24)


def list_jobs(
    bundle: RuntimeBundle,
    *,
    track_id: str | None = None,
    prefilter_only: bool = True,
    grade: ScoreGrade | None = None,
    application_status: ApplicationStatus | None = None,
    exclude_applied: bool = False,
    source_id: str | None = None,
    max_age_days: int | None = None,
    min_lexical_score: float | None = None,
    search: str | None = None,
    limit: int = 100,
    offset: int = 0,
    url_prefix: str = "/api",
    scope_to_user: bool = False,
) -> JobsListResponse:
    """List ingested jobs optionally scoped to a dynamic track_id, portal, age, and score."""
    if track_id is not None and track_id not in bundle.tracks:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    user_id = bundle.user.user_id
    where_clauses: list[str] = []
    params: list[Any] = []
    excluded_placeholders = ", ".join("?" for _ in _EXCLUDED_APPLIED_STATUSES)

    if track_id is not None:
        joins = """
            FROM jobs AS j
            JOIN job_matches AS jm
                ON jm.job_id = j.id AND jm.user_id = ? AND jm.track_id = ?
            LEFT JOIN applications AS a
                ON a.job_id = j.id AND a.user_id = jm.user_id AND a.track_id = jm.track_id
        """
        params.extend([user_id, track_id])
        where_clauses.append(
            "NOT EXISTS (SELECT 1 FROM permanent_rejects AS pr "
            "WHERE pr.user_id = ? AND pr.dedup_hash = j.dedup_hash)"
        )
        params.append(user_id)
        if prefilter_only:
            where_clauses.append("jm.prefilter_passed = 1")
        if grade is not None:
            where_clauses.append("jm.score_grade = ?")
            params.append(grade.value)
        if min_lexical_score is not None:
            where_clauses.append("jm.lexical_score IS NOT NULL AND jm.lexical_score >= ?")
            params.append(min_lexical_score)
        if application_status is not None:
            where_clauses.append("a.status = ?")
            params.append(application_status.value)
        elif exclude_applied:
            where_clauses.append(f"(a.status IS NULL OR a.status NOT IN ({excluded_placeholders}))")
            params.extend(_EXCLUDED_APPLIED_STATUSES)
        order_by = (
            "ORDER BY (jm.score_numeric IS NULL) ASC, jm.score_numeric DESC, "
            "(jm.lexical_score IS NULL) ASC, jm.lexical_score DESC, "
            "j.published_at DESC, j.id DESC"
        )
        select_cols = f"{_JOB_SELECT_COLUMNS}, {_MATCH_SELECT_COLUMNS}, {_APP_SELECT_COLUMNS}"
    else:
        joins = "FROM jobs AS j"
        order_by = "ORDER BY COALESCE(j.published_at, j.ingested_at) DESC, j.id DESC"
        select_cols = _JOB_SELECT_COLUMNS
        if scope_to_user or grade is not None or min_lexical_score is not None:
            sub_clauses = ["jm.job_id = j.id", "jm.user_id = ?"]
            sub_params: list[Any] = [user_id]
            if prefilter_only:
                sub_clauses.append("jm.prefilter_passed = 1")
            if grade is not None:
                sub_clauses.append("jm.score_grade = ?")
                sub_params.append(grade.value)
            if min_lexical_score is not None:
                sub_clauses.append("jm.lexical_score IS NOT NULL AND jm.lexical_score >= ?")
                sub_params.append(min_lexical_score)
            where_clauses.append(
                f"EXISTS (SELECT 1 FROM job_matches AS jm WHERE {' AND '.join(sub_clauses)})"
            )
            params.extend(sub_params)
        where_clauses.append(
            "NOT EXISTS (SELECT 1 FROM permanent_rejects AS pr "
            "WHERE pr.user_id = ? AND pr.dedup_hash = j.dedup_hash)"
        )
        params.append(user_id)
        if application_status is not None:
            where_clauses.append(
                "EXISTS (SELECT 1 FROM applications AS a "
                "WHERE a.job_id = j.id AND a.user_id = ? AND a.status = ?)"
            )
            params.extend([user_id, application_status.value])
        elif exclude_applied:
            where_clauses.append(
                "NOT EXISTS (SELECT 1 FROM applications AS a "
                "WHERE a.job_id = j.id AND a.user_id = ? "
                f"AND a.status IN ({excluded_placeholders}))"
            )
            params.extend([user_id, *_EXCLUDED_APPLIED_STATUSES])

    if source_id and source_id.strip():
        where_clauses.append("j.source_id = ?")
        params.append(source_id.strip())

    if max_age_days is not None:
        cutoff_iso = (datetime.now(UTC) - timedelta(days=max_age_days)).isoformat()
        where_clauses.append("julianday(COALESCE(j.published_at, j.ingested_at)) >= julianday(?)")
        params.append(cutoff_iso)

    if search and search.strip():
        needle = f"%{search.strip().lower()}%"
        where_clauses.append(
            "(LOWER(j.title) LIKE ? OR LOWER(j.company) LIKE ? "
            "OR LOWER(COALESCE(j.location, '')) LIKE ? OR LOWER(j.source_id) LIKE ?)"
        )
        params.extend([needle, needle, needle, needle])

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        new_cutoff = _resolve_new_offer_cutoff(conn, user_id)
        total_row = conn.execute(
            f"SELECT COUNT(*) AS total {joins} {where_sql};",
            tuple(params),
        ).fetchone()
        total = int(total_row["total"]) if total_row else 0
        rows = conn.execute(
            f"SELECT {select_cols} {joins} {where_sql} {order_by} LIMIT ? OFFSET ?;",
            (*params, limit, offset),
        ).fetchall()
        non_new_app_job_ids: set[int] = set()
        if track_id is None and rows:
            job_ids = [int(row["j_id"]) for row in rows]
            job_placeholders = ", ".join("?" for _ in job_ids)
            non_new_rows = conn.execute(
                "SELECT DISTINCT job_id FROM applications "
                f"WHERE user_id = ? AND status != ? AND job_id IN ({job_placeholders});",
                (user_id, ApplicationStatus.NEW.value, *job_ids),
            ).fetchall()
            non_new_app_job_ids = {int(r["job_id"]) for r in non_new_rows}
    finally:
        conn.close()

    items: list[JobListItem] = []
    for row in rows:
        job_view = _row_to_job_summary(row, prefix="j_")
        match_view = _row_to_match_view(row, prefix="m_") if track_id is not None else None
        app_view = (
            _row_to_application_view(
                row,
                data_dir=bundle.env.jobhunter_data_dir,
                prefix="a_",
                url_prefix=url_prefix,
            )
            if track_id is not None
            else None
        )
        if track_id is not None:
            has_non_new_app = app_view is not None and app_view.status != ApplicationStatus.NEW
        else:
            has_non_new_app = job_view.id in non_new_app_job_ids
        is_new = job_view.ingested_at >= new_cutoff and not has_non_new_app
        items.append(
            JobListItem(
                job=job_view,
                match=match_view,
                application=app_view,
                is_new=is_new,
            )
        )

    return JobsListResponse(total=total, items=items)


def get_job_detail(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str | None = None,
    url_prefix: str = "/api",
) -> JobDetailResponse:
    """Return full job offer detail plus per-track matches, contact email, and applications."""
    if track_id is not None and track_id not in bundle.tracks:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        job_row = conn.execute(
            f"SELECT {_JOB_SELECT_COLUMNS}, j.description_raw, j.raw_payload_json "
            "FROM jobs AS j WHERE j.id = ?;",
            (job_id,),
        ).fetchone()
        if job_row is None:
            msg = f"Job id {job_id} not found"
            raise KeyError(msg)

        user_id = bundle.user.user_id
        match_sql = (
            f"SELECT {_MATCH_SELECT_COLUMNS} FROM job_matches AS jm "
            "WHERE jm.job_id = ? AND jm.user_id = ?"
        )
        match_params: list[Any] = [job_id, user_id]
        if track_id is not None:
            match_sql += " AND jm.track_id = ?"
            match_params.append(track_id)
        match_sql += " ORDER BY jm.track_id ASC;"
        match_rows = conn.execute(match_sql, tuple(match_params)).fetchall()

        app_sql = (
            f"SELECT {_APP_SELECT_COLUMNS} FROM applications AS a "
            "WHERE a.job_id = ? AND a.user_id = ?"
        )
        app_params: list[Any] = [job_id, user_id]
        if track_id is not None:
            app_sql += " AND a.track_id = ?"
            app_params.append(track_id)
        app_sql += " ORDER BY a.track_id ASC;"
        app_rows = conn.execute(app_sql, tuple(app_params)).fetchall()
    finally:
        conn.close()

    matches = [
        view for row in match_rows if (view := _row_to_match_view(row, prefix="m_")) is not None
    ]
    applications = [
        view
        for row in app_rows
        if (
            view := _row_to_application_view(
                row,
                data_dir=bundle.env.jobhunter_data_dir,
                prefix="a_",
                url_prefix=url_prefix,
            )
        )
        is not None
    ]
    return JobDetailResponse(
        job=_row_to_job_summary(job_row, prefix="j_"),
        description_raw=str(job_row["description_raw"]),
        contact_email=_extract_contact_email(job_row["raw_payload_json"]),
        matches=matches,
        applications=applications,
    )


def reject_job_for_user(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str | None = None,
) -> RejectJobResponse:
    """Permanently reject a job offer for this user so it will not resurface."""
    if track_id is not None and track_id not in bundle.tracks:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)
    rejected = reject_job_permanently(bundle, job_id=job_id, track_id=track_id)
    if not rejected:
        msg = f"Job id {job_id} not found"
        raise KeyError(msg)
    return RejectJobResponse(
        user_id=bundle.user.user_id,
        job_id=job_id,
        rejected=True,
    )


def create_manual_offer_for_user(
    bundle: RuntimeBundle,
    *,
    request: ManualOfferRequest,
    url_prefix: str = "/api",
) -> JobDetailResponse:
    """Persist a manually submitted offer, score it for the user, and return its detail."""
    job_id = add_manual_offer(
        bundle,
        title=request.title,
        company=request.company,
        url=request.url,
        description=request.description,
        location=request.location,
        source_label=request.source_label,
        published_at=request.published_at,
        track_id=request.track_id,
    )
    return get_job_detail(
        bundle,
        job_id=job_id,
        track_id=request.track_id,
        url_prefix=url_prefix,
    )


def run_cleanup_for_user(
    bundle: RuntimeBundle,
    *,
    request: CleanupRequest | None = None,
) -> CleanupResponse:
    """Run expired offer cleanup for a user while protecting Kanban applications."""
    req = request or CleanupRequest()
    report = clean_expired_jobs(
        bundle,
        track_id=req.track_id,
        max_days_override=req.max_days_override,
    )
    return CleanupResponse(
        user_id=report.user_id,
        removed_matches=report.removed_matches,
        removed_orphan_jobs=report.removed_orphan_jobs,
        protected_kept=report.protected_kept,
    )


def list_applications(
    bundle: RuntimeBundle,
    *,
    track_id: str | None = None,
    status: ApplicationStatus | None = None,
    url_prefix: str = "/api",
) -> ApplicationsListResponse:
    """List Kanban applications enriched with job summary and match evaluation."""
    if track_id is not None and track_id not in bundle.tracks:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    user_id = bundle.user.user_id
    where_clauses: list[str] = ["a.user_id = ?"]
    params: list[Any] = [user_id]
    if track_id is not None:
        where_clauses.append("a.track_id = ?")
        params.append(track_id)
    if status is not None:
        where_clauses.append("a.status = ?")
        params.append(status.value)
    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        rows = conn.execute(
            f"""
            SELECT {_JOB_SELECT_COLUMNS}, {_MATCH_SELECT_COLUMNS}, {_APP_SELECT_COLUMNS}
            FROM applications AS a
            JOIN jobs AS j ON j.id = a.job_id
            LEFT JOIN job_matches AS jm
                ON jm.job_id = a.job_id AND jm.user_id = a.user_id AND jm.track_id = a.track_id
            {where_sql}
            ORDER BY a.updated_at DESC, a.id DESC;
            """,
            tuple(params),
        ).fetchall()
    finally:
        conn.close()

    items: list[KanbanApplicationItem] = []
    for row in rows:
        app_view = _row_to_application_view(
            row,
            data_dir=bundle.env.jobhunter_data_dir,
            prefix="a_",
            url_prefix=url_prefix,
        )
        if app_view is None:
            continue
        items.append(
            KanbanApplicationItem(
                job=_row_to_job_summary(row, prefix="j_"),
                match=_row_to_match_view(row, prefix="m_"),
                application=app_view,
            )
        )
    return ApplicationsListResponse(total=len(items), items=items)


def _utc_iso_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def score_single_job_for_track(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str,
    client: HermesClient | None = None,
    registry: IngestorRegistry | None = None,
) -> TrackMatchView:
    """Score one job offer for a dynamic track strictly outside any SQLite transaction."""
    track = bundle.tracks.get(track_id)
    if track is None:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    user_id = bundle.user.user_id
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        sync_tracks_to_db(conn, bundle.tracks, user_id=user_id)
        job_row = conn.execute(
            """
            SELECT source_id, external_id, dedup_hash, title, company, url,
                   location, work_mode, salary_min, salary_max, currency,
                   description_raw, published_at
            FROM jobs
            WHERE id = ?;
            """,
            (job_id,),
        ).fetchone()
        if job_row is None:
            msg = f"Job id {job_id} not found"
            raise KeyError(msg)
        existing_match = conn.execute(
            "SELECT prefilter_passed FROM job_matches "
            "WHERE user_id = ? AND job_id = ? AND track_id = ?;",
            (user_id, job_id, track_id),
        ).fetchone()
        offer = row_to_job_offer(job_row)
        prefilter_passed = (
            bool(existing_match["prefilter_passed"])
            if existing_match is not None
            else evaluate_offer_for_track(offer, track).passed
        )
    finally:
        conn.close()

    offer = enrich_job_description_in_db(
        bundle,
        job_id=job_id,
        offer=offer,
        registry=registry,
    )
    active_client = client or HermesClient.from_bundle(bundle)
    score_out = active_client.score_offer(
        offer,
        track,
        bundle.master_facts,
        respect_exclusion_windows=False,
    )
    scored_at = _utc_iso_now()

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                """
                INSERT INTO job_matches (
                    user_id, job_id, track_id, prefilter_passed, score_grade, score_numeric,
                    ats_keywords_matched_json, ats_keywords_missing_json, rationale, scored_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, job_id, track_id) DO UPDATE SET
                    score_grade = excluded.score_grade,
                    score_numeric = excluded.score_numeric,
                    ats_keywords_matched_json = excluded.ats_keywords_matched_json,
                    ats_keywords_missing_json = excluded.ats_keywords_missing_json,
                    rationale = excluded.rationale,
                    scored_at = excluded.scored_at;
                """,
                (
                    user_id,
                    job_id,
                    track_id,
                    1 if prefilter_passed else 0,
                    score_out.score_grade.value,
                    score_out.score_numeric,
                    json.dumps(score_out.ats_keywords_matched, ensure_ascii=False),
                    json.dumps(score_out.ats_keywords_missing, ensure_ascii=False),
                    score_out.rationale,
                    scored_at,
                ),
            )
        saved_row = conn.execute(
            f"SELECT {_MATCH_SELECT_COLUMNS} FROM job_matches AS jm "
            "WHERE jm.user_id = ? AND jm.job_id = ? AND jm.track_id = ?;",
            (user_id, job_id, track_id),
        ).fetchone()
    finally:
        conn.close()

    view = _row_to_match_view(saved_row, prefix="m_") if saved_row is not None else None
    if view is None:
        msg = f"Failed to reload job_match for job {job_id} and track {track_id!r}"
        raise RuntimeError(msg)
    return view


def run_batch_scoring(
    bundle: RuntimeBundle,
    *,
    limit: int = 25,
    client: HermesClient | None = None,
) -> BatchScoreResponse:
    """Sync dynamic tracks and score pending prefiltered offers via Hermes outside DB tx."""
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        sync_tracks_to_db(conn, bundle.tracks, user_id=bundle.user.user_id)
    finally:
        conn.close()

    scored = score_pending_matches(
        bundle,
        client=client,
        limit=limit,
        respect_exclusion_windows=False,
    )
    return BatchScoreResponse(scored_matches=scored)


def enrich_job_for_user(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str | None = None,
    registry: IngestorRegistry | None = None,
    url_prefix: str = "/api",
) -> EnrichJobResponse:
    """Force fetch_detail outside DB tx, persist improved JD, and recalculate lexical scores."""
    if track_id is not None and track_id not in bundle.tracks:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        job_row = conn.execute(
            """
            SELECT source_id, external_id, dedup_hash, title, company, url,
                   location, work_mode, salary_min, salary_max, currency,
                   description_raw, published_at
            FROM jobs
            WHERE id = ?;
            """,
            (job_id,),
        ).fetchone()
        if job_row is None:
            msg = f"Job id {job_id} not found"
            raise KeyError(msg)
        offer = row_to_job_offer(job_row)
    finally:
        conn.close()

    previous_length = len((offer.description_raw or "").strip())
    # Strictly outside any SQLite connection/transaction
    enriched_offer = enrich_job_description_in_db(
        bundle,
        job_id=job_id,
        offer=offer,
        registry=registry,
        force=True,
    )
    new_length = len((enriched_offer.description_raw or "").strip())
    was_enriched = enriched_offer.description_raw != offer.description_raw

    recalculated_matches = 0
    if was_enriched:
        recalculated_matches = recalculate_lexical_scores_for_job(
            bundle,
            job_id=job_id,
            offer=enriched_offer,
        )

    detail = get_job_detail(
        bundle,
        job_id=job_id,
        track_id=track_id,
        url_prefix=url_prefix,
    )
    return EnrichJobResponse(
        enriched=was_enriched,
        previous_length=previous_length,
        new_length=new_length,
        recalculated_matches=recalculated_matches,
        detail=detail,
    )


def prepare_cv_for_job_and_track(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str,
    language: CvLanguageOption | None = None,
    pii: PiiSettings | None = None,
    client: HermesClient | None = None,
    registry: IngestorRegistry | None = None,
    url_prefix: str = "/api",
) -> PrepareCvResponse:
    """Run 1-click Hermes tailoring + non-blocking QA warnings + offline RenderCV PDF."""
    if track_id not in bundle.tracks:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    user_id = bundle.user.user_id
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        sync_tracks_to_db(conn, bundle.tracks, user_id=user_id)
        job_row = conn.execute(
            """
            SELECT source_id, external_id, dedup_hash, title, company, url,
                   location, work_mode, salary_min, salary_max, currency,
                   description_raw, published_at
            FROM jobs
            WHERE id = ?;
            """,
            (job_id,),
        ).fetchone()
        offer = row_to_job_offer(job_row) if job_row is not None else None
    finally:
        conn.close()

    if offer is not None:
        enrich_job_description_in_db(
            bundle,
            job_id=job_id,
            offer=offer,
            registry=registry,
        )

    resolved_pii = pii if pii is not None else load_pii_for_user(user_id, env=bundle.env)
    artifact = prepare_tailored_cv_for_job(
        bundle,
        job_id=job_id,
        track_id=track_id,
        language=language,
        pii=resolved_pii,
        client=client,
        strict_qa=False,
    )

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        app_row = conn.execute(
            f"SELECT {_APP_SELECT_COLUMNS} FROM applications AS a "
            "WHERE a.user_id = ? AND a.job_id = ? AND a.track_id = ?;",
            (user_id, job_id, track_id),
        ).fetchone()
    finally:
        conn.close()

    app_view = (
        _row_to_application_view(
            app_row,
            data_dir=bundle.env.jobhunter_data_dir,
            prefix="a_",
            url_prefix=url_prefix,
        )
        if app_row is not None
        else None
    )
    if app_view is None or app_view.cv_download_url is None:
        msg = f"Application PDF record missing after render for job {job_id} ({track_id})"
        raise RuntimeError(msg)

    page_counts = {lang: item.page_count for lang, item in artifact.variants.items()}
    return PrepareCvResponse(
        application=app_view,
        cv_download_url=app_view.cv_download_url,
        cv_variants=app_view.cv_variants,
        page_counts=page_counts,
        form_answers=artifact.form_answers,
        evidence_ids_used=artifact.evidence_ids_used,
        qa_warnings=[
            QaViolationView(code=w.code, field_path=w.field_path, message=w.message)
            for w in artifact.qa_warnings
        ],
    )


def get_verified_cv_pdf_path(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str,
    lang: Literal["es", "en"] | None = None,
) -> Path:
    """Return the verified PDF path inside jobhunter_data_dir or raise 404 errors."""
    if track_id not in bundle.tracks:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        row = conn.execute(
            "SELECT cv_pdf_path, cv_variants_json FROM applications "
            "WHERE user_id = ? AND job_id = ? AND track_id = ?;",
            (bundle.user.user_id, job_id, track_id),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        msg = f"Application not found for job {job_id} and track {track_id!r}"
        raise KeyError(msg)

    data_dir = bundle.env.jobhunter_data_dir
    variants_map = _parse_str_dict(row["cv_variants_json"])
    safe_path: Path | None = None
    if lang is not None:
        if variants_map:
            safe_path = resolve_safe_cv_pdf_path(variants_map.get(lang), data_dir)
        else:
            # Retrocompatible fallback for pre-Fase-8 rows with cv_variants_json='{}'
            safe_path = resolve_safe_cv_pdf_path(row["cv_pdf_path"], data_dir)
    else:
        safe_path = resolve_safe_cv_pdf_path(row["cv_pdf_path"], data_dir)
        if safe_path is None:
            for candidate_raw in variants_map.values():
                safe_path = resolve_safe_cv_pdf_path(candidate_raw, data_dir)
                if safe_path is not None:
                    break

    if safe_path is None:
        msg = f"Verified CV PDF not available for job {job_id} and track {track_id!r}"
        raise FileNotFoundError(msg)
    return safe_path


def get_user_contact(bundle: RuntimeBundle) -> UserContactProfile:
    """Return local-only contact/PII profile for the selected user."""
    return load_user_contact(bundle.env, bundle.user.user_id)


_BASIC_EMAIL_RE = re.compile(r"^[^\s@]+@(?:[^\s@.]+\.)+[^\s@.]{2,}$")


def update_user_contact(
    bundle: RuntimeBundle,
    *,
    contact: UserContactProfile,
) -> UserContactProfile:
    """Persist local-only contact/PII profile to contact.yaml (0o600) without touching facts."""
    cleaned_email = contact.email.strip()
    if cleaned_email and not _BASIC_EMAIL_RE.match(cleaned_email):
        msg = "El correo electrónico ingresado no tiene un formato válido (ej. nombre@dominio.com)."
        raise ValueError(msg)

    cleaned_socials = [
        SocialNetworkEntry(
            network=entry.network.strip(),
            url_or_handle=entry.url_or_handle.strip(),
        )
        for entry in contact.social_networks
        if entry.network.strip() and entry.url_or_handle.strip()
    ]
    cleaned = UserContactProfile(
        schema_version=1,
        full_name=contact.full_name.strip(),
        email=cleaned_email,
        phone=contact.phone.strip(),
        location=contact.location.strip(),
        website=contact.website.strip(),
        social_networks=cleaned_socials,
    )
    save_user_contact(bundle.env, bundle.user.user_id, cleaned)
    return load_user_contact(bundle.env, bundle.user.user_id)


def generate_track_cv_preview_pdf(
    bundle: RuntimeBundle,
    *,
    track_id: str,
    language: Literal["es", "en"] | None = None,
) -> tuple[Path, Literal["es", "en"]]:
    """Render a $0 offline template preview PDF without calling Hermes or holding DB tx."""
    track = bundle.tracks.get(track_id)
    if track is None:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    effective_lang: Literal["es", "en"]
    if language is not None:
        effective_lang = language
    elif track.cv_settings.default_language in ("es", "en"):
        effective_lang = track.cv_settings.default_language
    else:
        effective_lang = "es"

    preview_dir = bundle.env.jobhunter_data_dir / "cvs" / bundle.user.user_id / "_previews"
    output_pdf_path = preview_dir / f"preview_{track.track_id}_{effective_lang}.pdf"
    render_template_preview_pdf(
        bundle,
        track_id=track.track_id,
        output_pdf_path=output_pdf_path,
        language=effective_lang,
    )
    safe_path = resolve_safe_cv_pdf_path(str(output_pdf_path), bundle.env.jobhunter_data_dir)
    if safe_path is None:
        msg = f"Preview PDF not available for track {track_id!r}"
        raise FileNotFoundError(msg)
    return safe_path, effective_lang


def upsert_application_for_job(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str,
    update: ApplicationUpdateRequest,
    url_prefix: str = "/api",
) -> KanbanApplicationItem:
    """Create or update an application Kanban state under BEGIN IMMEDIATE."""
    track = bundle.tracks.get(track_id)
    if track is None:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    user_id = bundle.user.user_id
    now = _utc_iso_now()
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        sync_tracks_to_db(conn, bundle.tracks, user_id=user_id)
        job_exists = conn.execute("SELECT 1 FROM jobs WHERE id = ?;", (job_id,)).fetchone()
        if job_exists is None:
            msg = f"Job id {job_id} not found"
            raise KeyError(msg)

        with write_transaction(conn):
            existing = conn.execute(
                """
                SELECT cv_pdf_path, form_answers_json, notes, applied_at
                FROM applications
                WHERE user_id = ? AND job_id = ? AND track_id = ?;
                """,
                (user_id, job_id, track_id),
            ).fetchone()

            cv_pdf_path = existing["cv_pdf_path"] if existing is not None else None
            if update.form_answers is not None:
                answers_json = json.dumps(update.form_answers, ensure_ascii=False)
            elif existing is not None and existing["form_answers_json"]:
                answers_json = str(existing["form_answers_json"])
            else:
                defaults = {
                    key: val
                    for key, val in (
                        ("introduction", track.form_answers.introduction),
                        ("salary_note", track.form_answers.salary_note),
                        ("availability_note", track.form_answers.availability_note),
                    )
                    if val.strip()
                }
                answers_json = json.dumps(defaults, ensure_ascii=False)

            notes = (
                update.notes
                if update.notes is not None
                else (existing["notes"] if existing is not None else None)
            )
            existing_applied = existing["applied_at"] if existing is not None else None
            applied_at = (
                existing_applied
                if existing_applied
                else (now if update.status == ApplicationStatus.APPLIED else None)
            )

            conn.execute(
                """
                INSERT INTO applications (
                    user_id, job_id, track_id, status, cv_pdf_path, form_answers_json,
                    notes, applied_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, job_id, track_id) DO UPDATE SET
                    status = excluded.status,
                    cv_pdf_path = excluded.cv_pdf_path,
                    form_answers_json = excluded.form_answers_json,
                    notes = excluded.notes,
                    applied_at = excluded.applied_at,
                    updated_at = excluded.updated_at;
                """,
                (
                    user_id,
                    job_id,
                    track_id,
                    update.status.value,
                    cv_pdf_path,
                    answers_json,
                    notes,
                    applied_at,
                    now,
                ),
            )

        joined = conn.execute(
            f"""
            SELECT {_JOB_SELECT_COLUMNS}, {_MATCH_SELECT_COLUMNS}, {_APP_SELECT_COLUMNS}
            FROM applications AS a
            JOIN jobs AS j ON j.id = a.job_id
            LEFT JOIN job_matches AS jm
                ON jm.job_id = a.job_id AND jm.user_id = a.user_id AND jm.track_id = a.track_id
            WHERE a.user_id = ? AND a.job_id = ? AND a.track_id = ?;
            """,
            (user_id, job_id, track_id),
        ).fetchone()
    finally:
        conn.close()

    if joined is None:
        msg = f"Failed to reload application for job {job_id} and track {track_id!r}"
        raise RuntimeError(msg)

    app_view = _row_to_application_view(
        joined,
        data_dir=bundle.env.jobhunter_data_dir,
        prefix="a_",
        url_prefix=url_prefix,
    )
    if app_view is None:
        msg = f"Invalid application state for job {job_id} and track {track_id!r}"
        raise RuntimeError(msg)

    return KanbanApplicationItem(
        job=_row_to_job_summary(joined, prefix="j_"),
        match=_row_to_match_view(joined, prefix="m_"),
        application=app_view,
    )


def _available_ingestor_ids(bundle: RuntimeBundle) -> list[str]:
    return [
        cfg.id
        for cfg in bundle.config.ingestors
        if not (cfg.type == "imap_eml" and not cfg.enabled)
    ]


def _location_presets_view() -> list[LocationPresetView]:
    return [
        LocationPresetView(
            id=preset.id,
            label=preset.label,
            description=preset.description,
            is_remote=preset.is_remote,
            synonyms=list(preset.synonyms),
            portal_preview={
                portal: list(values) for portal, values in preset.portal_translations.items()
            },
        )
        for preset in list_location_presets()
    ]


def _track_to_scoring_view(
    track: TrackProfile,
    bundle: RuntimeBundle,
) -> TrackScoringConfigView:
    return TrackScoringConfigView(
        track_id=track.track_id,
        display_name=track.display_name or track.track_id,
        color=track.color,
        purpose=track.purpose,
        enabled=track.enabled,
        is_default=track.is_default,
        cv_enabled=track.cv_enabled,
        effective_cv_enabled=_effective_cv_enabled(bundle.user, track),
        experience_level=track.experience_level,
        ingestors=list(track.ingestors),
        available_ingestors=_available_ingestor_ids(bundle),
        search_queries=list(track.search_queries),
        target_roles=list(track.target_roles),
        required_keywords=list(track.required_keywords),
        preferred_keywords=list(track.preferred_keywords),
        dealbreakers=list(track.dealbreakers),
        locations=canonicalize_locations(track.locations),
        location_presets=_location_presets_view(),
        work_modes=list(track.work_modes),
        salary_expectation=track.salary_expectation,
        availability=track.availability,
        form_answers=track.form_answers,
        cv_settings=track.cv_settings,
        lexical_scoring=track.lexical_scoring,
    )


def get_track_scoring_config(
    bundle: RuntimeBundle,
    *,
    track_id: str,
) -> TrackScoringConfigView:
    """Return editable lexical scoring, switches, and query configuration for a track."""
    track = bundle.tracks.get(track_id)
    if track is None:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)
    return _track_to_scoring_view(track, bundle)


def _clean_str_list(values: list[str]) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in values:
        item = raw.strip()
        if not item:
            continue
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(item)
    return cleaned


def update_track_scoring_config(
    bundle: RuntimeBundle,
    *,
    track_id: str,
    update: TrackScoringUpdateRequest,
) -> TrackScoringUpdateResponse:
    """Validate (anti-PII), atomically update track YAML (+ exclusive default), and recalculate."""
    track = bundle.tracks.get(track_id)
    if track is None:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    user_id = bundle.user.user_id
    updates: dict[str, Any] = {
        "search_queries": _clean_str_list(update.search_queries),
        "target_roles": _clean_str_list(update.target_roles),
        "required_keywords": _clean_str_list(update.required_keywords),
        "preferred_keywords": _clean_str_list(update.preferred_keywords),
        "dealbreakers": _clean_str_list(update.dealbreakers),
        "locations": canonicalize_locations(update.locations),
        "lexical_scoring": update.lexical_scoring,
    }
    if update.display_name is not None:
        cleaned_name = update.display_name.strip()
        if not cleaned_name:
            msg = "display_name cannot be empty"
            raise ValueError(msg)
        updates["display_name"] = cleaned_name
    if "color" in update.model_fields_set:
        updates["color"] = update.color
    if update.purpose is not None:
        updates["purpose"] = update.purpose.strip()
    if update.enabled is not None:
        updates["enabled"] = update.enabled
    if update.is_default is not None:
        updates["is_default"] = update.is_default
    if "cv_enabled" in update.model_fields_set:
        updates["cv_enabled"] = update.cv_enabled
    if update.experience_level is not None:
        updates["experience_level"] = update.experience_level
    if update.ingestors is not None:
        updates["ingestors"] = _clean_str_list(update.ingestors)
    if update.work_modes is not None:
        updates["work_modes"] = list(dict.fromkeys(update.work_modes))
    if update.salary_expectation is not None:
        updates["salary_expectation"] = update.salary_expectation
    if update.availability is not None:
        updates["availability"] = update.availability.strip()
    if update.form_answers is not None:
        updates["form_answers"] = update.form_answers
    if update.cv_settings is not None:
        excluded_ids = (
            _clean_str_list(update.cv_settings.excluded_evidence_ids)
            if "excluded_evidence_ids" in update.cv_settings.model_fields_set
            else list(track.cv_settings.excluded_evidence_ids)
        )
        updates["cv_settings"] = update.cv_settings.model_copy(
            update={
                "evidence_tags": _clean_str_list(update.cv_settings.evidence_tags),
                "excluded_evidence_ids": excluded_ids,
            }
        )

    merged_profile = track.model_copy(update=updates)
    saved_profile, _ = save_track_profile_yaml(
        merged_profile.model_dump(mode="json"),
        bundle.resolved_tracks_dir,
        db_path=bundle.env.jobhunter_db_path,
        user_id=user_id,
    )

    updated_tracks = dict(bundle.tracks)
    updated_tracks[track_id] = saved_profile
    if saved_profile.is_default:
        for other_id, other_track in list(bundle.tracks.items()):
            if other_id == track_id or not other_track.is_default:
                continue
            demoted, _ = save_track_profile_yaml(
                other_track.model_copy(update={"is_default": False}).model_dump(mode="json"),
                bundle.resolved_tracks_dir,
                db_path=bundle.env.jobhunter_db_path,
                user_id=user_id,
            )
            updated_tracks[other_id] = demoted

    updated_bundle = replace(bundle, tracks=updated_tracks)
    recalculated = recalculate_lexical_scores(updated_bundle, track_id=track_id)

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        passed_row = conn.execute(
            "SELECT COUNT(*) AS total FROM job_matches "
            "WHERE user_id = ? AND track_id = ? AND prefilter_passed = 1;",
            (user_id, track_id),
        ).fetchone()
        passed_matches = int(passed_row["total"]) if passed_row else 0
    finally:
        conn.close()

    return TrackScoringUpdateResponse(
        config=_track_to_scoring_view(saved_profile, updated_bundle),
        recalculated_matches=recalculated,
        passed_matches=passed_matches,
    )


def get_user_master_facts(bundle: RuntimeBundle) -> MasterFacts:
    """Return the validated MasterFacts career bank for the selected user."""
    return bundle.master_facts


def update_user_master_facts(
    bundle: RuntimeBundle,
    *,
    update: MasterFactsUpdateRequest,
) -> MasterFacts:
    """Assign missing evidence_ids, enforce anti-PII, and atomically save master_facts.yaml."""
    raw_payload = update.model_dump(mode="json")
    with_ids = assign_missing_evidence_ids(raw_payload)
    return save_master_facts_yaml(with_ids, bundle.resolved_master_facts_path)
