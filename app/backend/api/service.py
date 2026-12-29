"""SQLite WAL queries and service operations for the FastAPI operational plane."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from app.backend.api.schemas import (
    ApplicationsListResponse,
    ApplicationSummaryView,
    ApplicationUpdateRequest,
    BatchScoreResponse,
    IngestorHealthItem,
    JobDetailResponse,
    JobListItem,
    JobsListResponse,
    JobSummaryView,
    KanbanApplicationItem,
    PrepareCvResponse,
    ScraperHealthResponse,
    TrackMatchView,
    TrackScoringConfigView,
    TrackScoringUpdateRequest,
    TrackScoringUpdateResponse,
    TracksListResponse,
    TrackSummary,
)
from app.backend.cv_engine.rendercv_runner import prepare_tailored_cv_for_job
from app.backend.ingestors import IngestorRegistry
from app.backend.ingestors.enrichment import enrich_job_description_in_db
from app.backend.llm.hermes_client import HermesClient, row_to_job_offer, score_pending_matches
from app.backend.pipeline import recalculate_lexical_scores, sync_tracks_to_db
from app.backend.prefilter import evaluate_offer_for_track
from app.hermes.profiles import save_track_profile_yaml
from app.shared.config import PiiSettings, RuntimeBundle
from app.shared.contracts import (
    ApplicationStatus,
    LexicalMatchBreakdown,
    ScoreGrade,
    ScraperRunStatus,
    TrackProfile,
    WorkMode,
)
from app.shared.db import init_db, write_transaction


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


def _row_to_application_view(
    row: sqlite3.Row,
    *,
    data_dir: Path,
    prefix: str = "",
) -> ApplicationSummaryView | None:
    status_raw = row[f"{prefix}status"]
    if status_raw is None:
        return None
    job_id = int(row[f"{prefix}job_id"])
    track_id = str(row[f"{prefix}track_id"])
    safe_pdf = resolve_safe_cv_pdf_path(row[f"{prefix}cv_pdf_path"], data_dir)
    has_pdf = safe_pdf is not None
    return ApplicationSummaryView(
        job_id=job_id,
        track_id=track_id,
        status=ApplicationStatus(status_raw),
        has_cv_pdf=has_pdf,
        cv_download_url=(f"/api/jobs/{job_id}/tracks/{track_id}/cv.pdf" if has_pdf else None),
        form_answers=_parse_str_dict(row[f"{prefix}form_answers_json"]),
        notes=row[f"{prefix}notes"],
        applied_at=_parse_dt(row[f"{prefix}applied_at"]),
        updated_at=_require_dt(row[f"{prefix}updated_at"]),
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
                enabled=track.enabled,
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
    a.form_answers_json AS a_form_answers_json,
    a.notes AS a_notes,
    a.applied_at AS a_applied_at,
    a.updated_at AS a_updated_at
"""


def list_jobs(
    bundle: RuntimeBundle,
    *,
    track_id: str | None = None,
    prefilter_only: bool = True,
    grade: ScoreGrade | None = None,
    application_status: ApplicationStatus | None = None,
    search: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> JobsListResponse:
    """List ingested jobs optionally scoped to a dynamic track_id, score grade, and status."""
    if track_id is not None and track_id not in bundle.tracks:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    user_id = bundle.user.user_id
    where_clauses: list[str] = []
    params: list[Any] = []

    if track_id is not None:
        joins = """
            FROM jobs AS j
            JOIN job_matches AS jm
                ON jm.job_id = j.id AND jm.user_id = ? AND jm.track_id = ?
            LEFT JOIN applications AS a
                ON a.job_id = j.id AND a.user_id = jm.user_id AND a.track_id = jm.track_id
        """
        params.extend([user_id, track_id])
        if prefilter_only:
            where_clauses.append("jm.prefilter_passed = 1")
        if grade is not None:
            where_clauses.append("jm.score_grade = ?")
            params.append(grade.value)
        if application_status is not None:
            where_clauses.append("a.status = ?")
            params.append(application_status.value)
        order_by = (
            "ORDER BY (jm.score_numeric IS NULL) ASC, jm.score_numeric DESC, "
            "(jm.lexical_score IS NULL) ASC, jm.lexical_score DESC, "
            "j.published_at DESC, j.id DESC"
        )
        select_cols = f"{_JOB_SELECT_COLUMNS}, {_MATCH_SELECT_COLUMNS}, {_APP_SELECT_COLUMNS}"
    else:
        joins = "FROM jobs AS j"
        order_by = "ORDER BY j.ingested_at DESC, j.id DESC"
        select_cols = _JOB_SELECT_COLUMNS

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
        total_row = conn.execute(
            f"SELECT COUNT(*) AS total {joins} {where_sql};",
            tuple(params),
        ).fetchone()
        total = int(total_row["total"]) if total_row else 0
        rows = conn.execute(
            f"SELECT {select_cols} {joins} {where_sql} {order_by} LIMIT ? OFFSET ?;",
            (*params, limit, offset),
        ).fetchall()
    finally:
        conn.close()

    items: list[JobListItem] = []
    for row in rows:
        job_view = _row_to_job_summary(row, prefix="j_")
        match_view = _row_to_match_view(row, prefix="m_") if track_id is not None else None
        app_view = (
            _row_to_application_view(row, data_dir=bundle.env.jobhunter_data_dir, prefix="a_")
            if track_id is not None
            else None
        )
        items.append(JobListItem(job=job_view, match=match_view, application=app_view))

    return JobsListResponse(total=total, items=items)


def get_job_detail(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str | None = None,
) -> JobDetailResponse:
    """Return full job offer detail plus per-track ATS matches and applications."""
    if track_id is not None and track_id not in bundle.tracks:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        job_row = conn.execute(
            f"SELECT {_JOB_SELECT_COLUMNS}, j.description_raw FROM jobs AS j WHERE j.id = ?;",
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
            )
        )
        is not None
    ]
    return JobDetailResponse(
        job=_row_to_job_summary(job_row, prefix="j_"),
        description_raw=str(job_row["description_raw"]),
        matches=matches,
        applications=applications,
    )


def list_applications(
    bundle: RuntimeBundle,
    *,
    track_id: str | None = None,
    status: ApplicationStatus | None = None,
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


def prepare_cv_for_job_and_track(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str,
    pii: PiiSettings | None = None,
    client: HermesClient | None = None,
    registry: IngestorRegistry | None = None,
) -> PrepareCvResponse:
    """Run 1-click Hermes tailoring + fail-closed QA gate + offline RenderCV PDF generation."""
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

    artifact = prepare_tailored_cv_for_job(
        bundle,
        job_id=job_id,
        track_id=track_id,
        pii=pii,
        client=client,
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
        )
        if app_row is not None
        else None
    )
    if app_view is None or app_view.cv_download_url is None:
        msg = f"Application PDF record missing after render for job {job_id} ({track_id})"
        raise RuntimeError(msg)

    return PrepareCvResponse(
        application=app_view,
        cv_download_url=app_view.cv_download_url,
        form_answers=artifact.form_answers,
        evidence_ids_used=artifact.evidence_ids_used,
    )


def get_verified_cv_pdf_path(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str,
) -> Path:
    """Return the verified PDF path inside jobhunter_data_dir or raise 404 errors."""
    if track_id not in bundle.tracks:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        row = conn.execute(
            "SELECT cv_pdf_path FROM applications "
            "WHERE user_id = ? AND job_id = ? AND track_id = ?;",
            (bundle.user.user_id, job_id, track_id),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        msg = f"Application not found for job {job_id} and track {track_id!r}"
        raise KeyError(msg)

    safe_path = resolve_safe_cv_pdf_path(row["cv_pdf_path"], bundle.env.jobhunter_data_dir)
    if safe_path is None:
        msg = f"Verified CV PDF not available for job {job_id} and track {track_id!r}"
        raise FileNotFoundError(msg)
    return safe_path


def upsert_application_for_job(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str,
    update: ApplicationUpdateRequest,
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
    )
    if app_view is None:
        msg = f"Invalid application state for job {job_id} and track {track_id!r}"
        raise RuntimeError(msg)

    return KanbanApplicationItem(
        job=_row_to_job_summary(joined, prefix="j_"),
        match=_row_to_match_view(joined, prefix="m_"),
        application=app_view,
    )


def _track_to_scoring_view(track: TrackProfile) -> TrackScoringConfigView:
    return TrackScoringConfigView(
        track_id=track.track_id,
        display_name=track.display_name or track.track_id,
        search_queries=list(track.search_queries),
        target_roles=list(track.target_roles),
        required_keywords=list(track.required_keywords),
        preferred_keywords=list(track.preferred_keywords),
        dealbreakers=list(track.dealbreakers),
        locations=list(track.locations),
        lexical_scoring=track.lexical_scoring,
    )


def get_track_scoring_config(
    bundle: RuntimeBundle,
    *,
    track_id: str,
) -> TrackScoringConfigView:
    """Return editable lexical scoring and query configuration for a dynamic track."""
    track = bundle.tracks.get(track_id)
    if track is None:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)
    return _track_to_scoring_view(track)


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
    """Validate (anti-PII), atomically update track YAML, and recalculate lexical scores."""
    track = bundle.tracks.get(track_id)
    if track is None:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)

    merged_profile = track.model_copy(
        update={
            "search_queries": _clean_str_list(update.search_queries),
            "target_roles": _clean_str_list(update.target_roles),
            "required_keywords": _clean_str_list(update.required_keywords),
            "preferred_keywords": _clean_str_list(update.preferred_keywords),
            "dealbreakers": _clean_str_list(update.dealbreakers),
            "locations": _clean_str_list(update.locations),
            "lexical_scoring": update.lexical_scoring,
        }
    )
    saved_profile, _ = save_track_profile_yaml(
        merged_profile.model_dump(mode="json"),
        bundle.resolved_tracks_dir,
        db_path=bundle.env.jobhunter_db_path,
        user_id=bundle.user.user_id,
    )
    updated_bundle = replace(
        bundle,
        tracks={**bundle.tracks, track_id: saved_profile},
    )
    recalculated = recalculate_lexical_scores(updated_bundle, track_id=track_id)
    return TrackScoringUpdateResponse(
        config=_track_to_scoring_view(saved_profile),
        recalculated_matches=recalculated,
    )
