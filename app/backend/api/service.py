"""SQLite WAL queries and service operations for the FastAPI operational plane."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from app.backend.api.schemas import (
    ApplicationsListResponse,
    ApplicationSummaryView,
    IngestorHealthItem,
    JobDetailResponse,
    JobListItem,
    JobsListResponse,
    JobSummaryView,
    KanbanApplicationItem,
    ScraperHealthResponse,
    TrackMatchView,
    TracksListResponse,
    TrackSummary,
)
from app.shared.config import RuntimeBundle
from app.shared.contracts import (
    ApplicationStatus,
    ScoreGrade,
    ScraperRunStatus,
    WorkMode,
)
from app.shared.db import init_db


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
                GROUP BY track_id;
                """
            ).fetchall()
        }
        app_counts = {
            str(row["track_id"]): int(row["apps_count"])
            for row in conn.execute(
                "SELECT track_id, COUNT(*) AS apps_count FROM applications GROUP BY track_id;"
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

    where_clauses: list[str] = []
    params: list[Any] = []

    if track_id is not None:
        joins = """
            FROM jobs AS j
            JOIN job_matches AS jm ON jm.job_id = j.id AND jm.track_id = ?
            LEFT JOIN applications AS a ON a.job_id = j.id AND a.track_id = jm.track_id
        """
        params.append(track_id)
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
            "j.ingested_at DESC, j.id DESC"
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

        match_sql = f"SELECT {_MATCH_SELECT_COLUMNS} FROM job_matches AS jm WHERE jm.job_id = ?"
        match_params: list[Any] = [job_id]
        if track_id is not None:
            match_sql += " AND jm.track_id = ?"
            match_params.append(track_id)
        match_sql += " ORDER BY jm.track_id ASC;"
        match_rows = conn.execute(match_sql, tuple(match_params)).fetchall()

        app_sql = f"SELECT {_APP_SELECT_COLUMNS} FROM applications AS a WHERE a.job_id = ?"
        app_params: list[Any] = [job_id]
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

    where_clauses: list[str] = []
    params: list[Any] = []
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
            LEFT JOIN job_matches AS jm ON jm.job_id = a.job_id AND jm.track_id = a.track_id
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
