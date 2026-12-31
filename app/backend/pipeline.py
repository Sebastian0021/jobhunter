"""Ingestion pipeline: fetch outside DB tx, deduplicate, log scraper_runs, prefilter."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.backend.ingestors import BaseIngestor, IngestorRegistry, default_registry
from app.backend.ingestors.base import compute_dedup_hash
from app.backend.observability.healthchecks import HealthchecksClient
from app.backend.prefilter import PrefilterResult, evaluate_offer_for_track
from app.shared.config import DEFAULT_USER_ID, EnvSettings, RuntimeBundle, load_runtime_bundle
from app.shared.contracts import (
    ApplicationStatus,
    JobOffer,
    ScraperRunStatus,
    TrackProfile,
    UserProfile,
    WorkMode,
)
from app.shared.db import init_db, write_transaction

PROTECTED_APPLICATION_STATUSES = frozenset(
    {
        ApplicationStatus.SHORTLISTED.value,
        ApplicationStatus.PREPARED.value,
        ApplicationStatus.APPLIED.value,
        ApplicationStatus.REPLIED.value,
        ApplicationStatus.INTERVIEW.value,
        ApplicationStatus.OFFER.value,
        ApplicationStatus.ARCHIVED.value,
    }
)


def _utc_iso_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _normalize_utc(dt: datetime | None = None) -> datetime:
    ref = dt if dt is not None else datetime.now(UTC)
    return ref.replace(tzinfo=UTC) if ref.tzinfo is None else ref.astimezone(UTC)


def _is_offer_expired(
    published_at: datetime | None,
    ingested_at: datetime | None,
    *,
    max_active_days: int,
    now_utc: datetime,
) -> bool:
    ref_dt = published_at or ingested_at
    if ref_dt is None:
        return False
    age_days = (now_utc - _normalize_utc(ref_dt)).total_seconds() / 86400.0
    return age_days > max_active_days


@dataclass(frozen=True)
class CleanupReport:
    user_id: str
    removed_matches: int
    removed_orphan_jobs: int
    protected_kept: int


@dataclass(frozen=True)
class PipelineProgressEvent:
    stage: str
    message: str
    ingestor_id: str | None = None
    current: int = 0
    total: int = 0
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class IngestorRunSummary:
    ingestor_id: str
    status: str
    items_fetched: int
    items_new: int
    prefilter_passed: int
    error_message: str | None = None
    skipped_rejected: int = 0


@dataclass(frozen=True)
class PipelineReport:
    dry_run: bool
    tracks_active: int
    runs: list[IngestorRunSummary] = field(default_factory=list)
    cleanup: CleanupReport | None = None
    recalculated_matches: int = 0

    @property
    def total_fetched(self) -> int:
        return sum(r.items_fetched for r in self.runs)

    @property
    def total_new(self) -> int:
        return sum(r.items_new for r in self.runs)

    def to_json(self) -> str:
        payload = {
            "dry_run": self.dry_run,
            "tracks_active": self.tracks_active,
            "total_fetched": self.total_fetched,
            "total_new": self.total_new,
            "cleanup": asdict(self.cleanup) if self.cleanup is not None else None,
            "recalculated_matches": self.recalculated_matches,
            "runs": [asdict(r) for r in self.runs],
        }
        return json.dumps(payload, indent=2, ensure_ascii=False)


def sync_user_to_db(conn: sqlite3.Connection, user: UserProfile) -> None:
    """Upsert user metadata into SQLite for multi-user FK integrity."""
    now = _utc_iso_now()
    with write_transaction(conn):
        conn.execute(
            """
            INSERT INTO users (
                user_id, display_name, cv_enabled, default_max_active_days, updated_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                display_name = excluded.display_name,
                cv_enabled = excluded.cv_enabled,
                default_max_active_days = excluded.default_max_active_days,
                updated_at = excluded.updated_at;
            """,
            (
                user.user_id,
                user.display_name,
                1 if user.cv_enabled else 0,
                user.default_max_active_days,
                now,
            ),
        )


def sync_tracks_to_db(
    conn: sqlite3.Connection,
    tracks: dict[str, TrackProfile],
    *,
    user_id: str = DEFAULT_USER_ID,
) -> int:
    """Upsert metadata of 0..N dynamic tracks for a user into SQLite for FK integrity."""
    if not tracks:
        return 0
    now = _utc_iso_now()
    with write_transaction(conn):
        conn.execute(
            """
            INSERT OR IGNORE INTO users (
                user_id, display_name, cv_enabled, default_max_active_days, updated_at
            )
            VALUES (?, ?, 1, 14, ?);
            """,
            (user_id, user_id, now),
        )
        for track in tracks.values():
            config_hash = hashlib.sha256(track.model_dump_json().encode("utf-8")).hexdigest()[:16]
            conn.execute(
                """
                INSERT INTO tracks (
                    user_id, track_id, display_name, enabled, is_default, config_hash, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, track_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    enabled = excluded.enabled,
                    is_default = excluded.is_default,
                    config_hash = excluded.config_hash,
                    updated_at = excluded.updated_at;
                """,
                (
                    user_id,
                    track.track_id,
                    track.display_name or track.track_id,
                    1 if track.enabled else 0,
                    1 if track.is_default else 0,
                    config_hash,
                    now,
                ),
            )
    return len(tracks)


def _parse_optional_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    parsed = datetime.fromisoformat(normalized)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _upsert_job_match(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    offer: JobOffer,
    track: TrackProfile,
    user_id: str = DEFAULT_USER_ID,
    now_utc: datetime | None = None,
    force_prefilter_pass: bool = False,
) -> PrefilterResult:
    """Evaluate and upsert lexical score/breakdown without overwriting LLM evaluation columns."""
    result = evaluate_offer_for_track(offer, track, now_utc=now_utc)
    prefilter_flag = 1 if (force_prefilter_pass or result.passed) else 0
    conn.execute(
        """
        INSERT INTO job_matches (
            user_id, job_id, track_id, prefilter_passed, lexical_score, lexical_breakdown_json,
            ats_keywords_matched_json, ats_keywords_missing_json, rationale
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, job_id, track_id) DO UPDATE SET
            prefilter_passed = excluded.prefilter_passed,
            lexical_score = excluded.lexical_score,
            lexical_breakdown_json = excluded.lexical_breakdown_json,
            ats_keywords_matched_json = CASE
                WHEN job_matches.scored_at IS NULL THEN excluded.ats_keywords_matched_json
                ELSE job_matches.ats_keywords_matched_json
            END,
            ats_keywords_missing_json = CASE
                WHEN job_matches.scored_at IS NULL THEN excluded.ats_keywords_missing_json
                ELSE job_matches.ats_keywords_missing_json
            END,
            rationale = CASE
                WHEN job_matches.scored_at IS NULL THEN excluded.rationale
                ELSE job_matches.rationale
            END;
        """,
        (
            user_id,
            job_id,
            track.track_id,
            prefilter_flag,
            result.lexical_score,
            result.breakdown.model_dump_json(),
            json.dumps(result.matched_keywords, ensure_ascii=False),
            json.dumps(result.missing_keywords, ensure_ascii=False),
            result.reason,
        ),
    )
    return result


def _resolve_requested_track_ids(
    bundle: RuntimeBundle,
    *,
    track_id: str | None = None,
    track_ids: Sequence[str] | None = None,
) -> list[str] | None:
    if track_ids is None and track_id is None:
        return None
    ordered: list[str] = []
    if track_ids is not None:
        for raw in track_ids:
            cleaned = raw.strip()
            if cleaned and cleaned not in ordered:
                ordered.append(cleaned)
    if track_id is not None:
        cleaned_single = track_id.strip()
        if cleaned_single and cleaned_single not in ordered:
            ordered.append(cleaned_single)
    if not ordered:
        msg = "track_ids cannot be empty"
        raise ValueError(msg)
    for tid in ordered:
        if tid not in bundle.tracks:
            msg = f"Unknown track_id {tid!r}"
            raise KeyError(msg)
    return ordered


def _recalculate_lexical_scores_conn(
    conn: sqlite3.Connection,
    bundle: RuntimeBundle,
    *,
    track_id: str | None = None,
    track_ids: Sequence[str] | None = None,
    now_utc: datetime | None = None,
) -> int:
    selected_ids = _resolve_requested_track_ids(bundle, track_id=track_id, track_ids=track_ids)
    if selected_ids is not None:
        target_tracks = [bundle.tracks[tid] for tid in selected_ids]
    else:
        target_tracks = [t for t in bundle.tracks.values() if t.enabled]

    if not target_tracks:
        return 0

    user_id = bundle.user.user_id
    updated = 0
    for track in target_tracks:
        rows = conn.execute(
            """
            SELECT
                j.id AS job_id,
                j.source_id,
                j.external_id,
                j.dedup_hash,
                j.title,
                j.company,
                j.url,
                j.location,
                j.work_mode,
                j.salary_min,
                j.salary_max,
                j.currency,
                j.description_raw,
                j.published_at
            FROM job_matches AS jm
            JOIN jobs AS j ON j.id = jm.job_id
            WHERE jm.user_id = ? AND jm.track_id = ?;
            """,
            (user_id, track.track_id),
        ).fetchall()
        if not rows:
            continue
        with write_transaction(conn):
            for row in rows:
                work_mode_raw = row["work_mode"]
                offer = JobOffer(
                    source_id=row["source_id"],
                    external_id=row["external_id"],
                    dedup_hash=row["dedup_hash"],
                    title=row["title"],
                    company=row["company"],
                    url=row["url"],
                    location=row["location"],
                    work_mode=WorkMode(work_mode_raw) if work_mode_raw else None,
                    salary_min=row["salary_min"],
                    salary_max=row["salary_max"],
                    currency=row["currency"],
                    description_raw=row["description_raw"],
                    published_at=_parse_optional_dt(row["published_at"]),
                )
                _upsert_job_match(
                    conn,
                    job_id=int(row["job_id"]),
                    offer=offer,
                    track=track,
                    user_id=user_id,
                    now_utc=now_utc,
                    force_prefilter_pass=str(offer.external_id).startswith("manual-"),
                )
                updated += 1
    return updated


def recalculate_lexical_scores(
    bundle: RuntimeBundle,
    *,
    track_id: str | None = None,
    track_ids: Sequence[str] | None = None,
    now_utc: datetime | None = None,
) -> int:
    """Re-evaluate existing job_matches lexical scores without touching LLM columns."""
    _resolve_requested_track_ids(bundle, track_id=track_id, track_ids=track_ids)

    user_id = bundle.user.user_id
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        sync_user_to_db(conn, bundle.user)
        sync_tracks_to_db(conn, bundle.tracks, user_id=user_id)
        return _recalculate_lexical_scores_conn(
            conn, bundle, track_id=track_id, track_ids=track_ids, now_utc=now_utc
        )
    finally:
        conn.close()


def recalculate_lexical_scores_for_job(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    offer: JobOffer,
    now_utc: datetime | None = None,
) -> int:
    """Re-evaluate lexical scores for one job across the user's tracks without touching AI."""
    user_id = bundle.user.user_id
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        sync_user_to_db(conn, bundle.user)
        sync_tracks_to_db(conn, bundle.tracks, user_id=user_id)
        existing_rows = conn.execute(
            "SELECT track_id FROM job_matches WHERE user_id = ? AND job_id = ?;",
            (user_id, job_id),
        ).fetchall()
        target_ids: list[str] = [
            str(r["track_id"]) for r in existing_rows if str(r["track_id"]) in bundle.tracks
        ]
        for tid, track in bundle.tracks.items():
            if not track.enabled or tid in target_ids:
                continue
            if not track.ingestors or offer.source_id in track.ingestors:
                target_ids.append(tid)
        if not target_ids:
            return 0
        is_manual = str(offer.external_id).startswith("manual-")
        with write_transaction(conn):
            for tid in target_ids:
                _upsert_job_match(
                    conn,
                    job_id=job_id,
                    offer=offer,
                    track=bundle.tracks[tid],
                    user_id=user_id,
                    now_utc=now_utc,
                    force_prefilter_pass=is_manual,
                )
        return len(target_ids)
    finally:
        conn.close()


def _clean_expired_jobs_conn(
    conn: sqlite3.Connection,
    bundle: RuntimeBundle,
    *,
    track_id: str | None = None,
    track_ids: Sequence[str] | None = None,
    max_days_override: int | None = None,
    now_utc: datetime | None = None,
) -> CleanupReport:
    selected_ids = _resolve_requested_track_ids(bundle, track_id=track_id, track_ids=track_ids)
    if max_days_override is not None and max_days_override < 1:
        msg = f"max_days_override must be >= 1, got {max_days_override}"
        raise ValueError(msg)

    ref_now = _normalize_utc(now_utc)
    user_id = bundle.user.user_id

    if selected_ids is not None:
        placeholders = ", ".join("?" for _ in selected_ids)
        rows = conn.execute(
            f"""
            SELECT
                jm.id AS match_id,
                jm.job_id,
                jm.track_id,
                j.published_at,
                j.ingested_at,
                a.status AS app_status
            FROM job_matches AS jm
            JOIN jobs AS j ON j.id = jm.job_id
            LEFT JOIN applications AS a
              ON a.user_id = jm.user_id AND a.job_id = jm.job_id AND a.track_id = jm.track_id
            WHERE jm.user_id = ? AND jm.track_id IN ({placeholders});
            """,
            (user_id, *selected_ids),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT
                jm.id AS match_id,
                jm.job_id,
                jm.track_id,
                j.published_at,
                j.ingested_at,
                a.status AS app_status
            FROM job_matches AS jm
            JOIN jobs AS j ON j.id = jm.job_id
            LEFT JOIN applications AS a
              ON a.user_id = jm.user_id AND a.job_id = jm.job_id AND a.track_id = jm.track_id
            WHERE jm.user_id = ?;
            """,
            (user_id,),
        ).fetchall()

    to_remove: list[tuple[int, int, str, str | None]] = []
    protected_kept = 0
    for row in rows:
        row_track_id = str(row["track_id"])
        if max_days_override is not None:
            max_days = max_days_override
        elif row_track_id in bundle.tracks:
            max_days = bundle.tracks[row_track_id].lexical_scoring.max_active_days
        else:
            max_days = bundle.user.default_max_active_days

        expired = _is_offer_expired(
            _parse_optional_dt(row["published_at"]),
            _parse_optional_dt(row["ingested_at"]),
            max_active_days=max_days,
            now_utc=ref_now,
        )
        if not expired:
            continue

        app_status = str(row["app_status"]) if row["app_status"] is not None else None
        if app_status in PROTECTED_APPLICATION_STATUSES:
            protected_kept += 1
            continue
        to_remove.append((int(row["match_id"]), int(row["job_id"]), row_track_id, app_status))

    removed_orphan_jobs = 0
    if to_remove:
        affected_job_ids = {item[1] for item in to_remove}
        with write_transaction(conn):
            for match_id, job_id, row_track_id, app_status in to_remove:
                conn.execute("DELETE FROM job_matches WHERE id = ?;", (match_id,))
                if app_status in {ApplicationStatus.NEW.value, ApplicationStatus.REJECTED.value}:
                    conn.execute(
                        """
                        DELETE FROM applications
                        WHERE user_id = ? AND job_id = ? AND track_id = ?
                          AND status IN ('new', 'rejected');
                        """,
                        (user_id, job_id, row_track_id),
                    )
            for job_id in affected_job_ids:
                cursor = conn.execute(
                    """
                    DELETE FROM jobs
                    WHERE id = ?
                      AND NOT EXISTS (SELECT 1 FROM job_matches jm WHERE jm.job_id = jobs.id)
                      AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.job_id = jobs.id);
                    """,
                    (job_id,),
                )
                removed_orphan_jobs += cursor.rowcount

    return CleanupReport(
        user_id=user_id,
        removed_matches=len(to_remove),
        removed_orphan_jobs=removed_orphan_jobs,
        protected_kept=protected_kept,
    )


def clean_expired_jobs(
    bundle: RuntimeBundle,
    *,
    track_id: str | None = None,
    max_days_override: int | None = None,
    now_utc: datetime | None = None,
) -> CleanupReport:
    """Remove expired ignored job_matches (by COALESCE(published_at, ingested_at))
    while strictly preserving tracked Kanban applications."""
    if track_id is not None and track_id not in bundle.tracks:
        msg = f"Unknown track_id {track_id!r}"
        raise KeyError(msg)
    if max_days_override is not None and max_days_override < 1:
        msg = f"max_days_override must be >= 1, got {max_days_override}"
        raise ValueError(msg)

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        return _clean_expired_jobs_conn(
            conn,
            bundle,
            track_id=track_id,
            max_days_override=max_days_override,
            now_utc=now_utc,
        )
    finally:
        conn.close()


def reject_job_permanently(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str | None = None,
) -> bool:
    """Permanently reject a job for this user and remove active matches and new apps."""
    user_id = bundle.user.user_id
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        sync_user_to_db(conn, bundle.user)
        row = conn.execute(
            "SELECT id, source_id, external_id, dedup_hash FROM jobs WHERE id = ?;",
            (job_id,),
        ).fetchone()
        if row is None:
            return False

        now_iso = _utc_iso_now()
        with write_transaction(conn):
            conn.execute(
                """
                INSERT INTO permanent_rejects (
                    user_id, dedup_hash, source_id, external_id, rejected_at
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id, dedup_hash) DO UPDATE SET
                    source_id = excluded.source_id,
                    external_id = excluded.external_id,
                    rejected_at = excluded.rejected_at;
                """,
                (
                    user_id,
                    str(row["dedup_hash"]),
                    str(row["source_id"]),
                    str(row["external_id"]),
                    now_iso,
                ),
            )
            # permanent_rejects is keyed by (user_id, dedup_hash), so remove
            # matches/new apps across all tracks of this user only.
            _ = track_id
            conn.execute(
                "DELETE FROM job_matches WHERE user_id = ? AND job_id = ?;",
                (user_id, job_id),
            )
            conn.execute(
                """
                DELETE FROM applications
                WHERE user_id = ? AND job_id = ? AND status = 'new';
                """,
                (user_id, job_id),
            )
        return True
    finally:
        conn.close()


def add_manual_offer(
    bundle: RuntimeBundle,
    *,
    title: str,
    company: str,
    url: str,
    description: str,
    location: str | None = None,
    source_label: str = "manual",
    published_at: datetime | None = None,
    track_id: str | None = None,
    now_utc: datetime | None = None,
) -> int:
    """Insert a manually submitted job offer and evaluate it against active tracks."""
    clean_title = title.strip()
    clean_company = company.strip()
    clean_url = url.strip()
    if not clean_title or not clean_company or not clean_url:
        msg = "title, company, and url must be non-empty"
        raise ValueError(msg)

    if track_id is not None:
        track = bundle.tracks.get(track_id)
        if track is None:
            msg = f"Unknown track_id {track_id!r}"
            raise KeyError(msg)
        target_tracks = [track]
    else:
        target_tracks = [t for t in bundle.tracks.values() if t.enabled]

    source_id = source_label.strip() or "manual"
    ref_now = _normalize_utc(now_utc)
    pub_dt = _normalize_utc(published_at) if published_at is not None else ref_now
    dedup_hash = compute_dedup_hash(source_id, clean_title, clean_company, clean_url)
    external_id = f"manual-{dedup_hash[:16]}"
    offer = JobOffer(
        source_id=source_id,
        external_id=external_id,
        dedup_hash=dedup_hash,
        title=clean_title,
        company=clean_company,
        url=clean_url,
        location=location.strip() if location and location.strip() else None,
        description_raw=description.strip(),
        published_at=pub_dt,
        ingested_at=ref_now,
        raw_payload={"manual": True},
    )

    user_id = bundle.user.user_id
    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        sync_user_to_db(conn, bundle.user)
        sync_tracks_to_db(conn, bundle.tracks, user_id=user_id)
        with write_transaction(conn):
            conn.execute(
                """
                INSERT OR IGNORE INTO jobs (
                    source_id, external_id, dedup_hash, title, company, url,
                    location, work_mode, salary_min, salary_max, currency,
                    description_raw, published_at, ingested_at, raw_payload_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    offer.source_id,
                    offer.external_id,
                    offer.dedup_hash,
                    offer.title,
                    offer.company,
                    offer.url,
                    offer.location,
                    None,
                    None,
                    None,
                    None,
                    offer.description_raw,
                    offer.published_at.isoformat() if offer.published_at else None,
                    offer.ingested_at.isoformat(),
                    json.dumps(offer.raw_payload, ensure_ascii=False),
                ),
            )
            row = conn.execute(
                "SELECT id FROM jobs WHERE dedup_hash = ? OR (source_id = ? AND external_id = ?);",
                (offer.dedup_hash, offer.source_id, offer.external_id),
            ).fetchone()
            assert row is not None
            job_id = int(row["id"])
            conn.execute(
                "DELETE FROM permanent_rejects WHERE user_id = ? AND dedup_hash = ?;",
                (user_id, offer.dedup_hash),
            )
            for track in target_tracks:
                _upsert_job_match(
                    conn,
                    job_id=job_id,
                    offer=offer,
                    track=track,
                    user_id=user_id,
                    now_utc=ref_now,
                    force_prefilter_pass=True,
                )
        return job_id
    finally:
        conn.close()


def _load_permanent_rejects(
    conn: sqlite3.Connection,
    user_id: str,
) -> tuple[set[str], set[tuple[str, str]]]:
    rows = conn.execute(
        "SELECT dedup_hash, source_id, external_id FROM permanent_rejects WHERE user_id = ?;",
        (user_id,),
    ).fetchall()
    rejected_hashes = {str(r["dedup_hash"]) for r in rows if r["dedup_hash"]}
    rejected_pairs = {
        (str(r["source_id"]), str(r["external_id"]))
        for r in rows
        if r["source_id"] and r["external_id"]
    }
    return rejected_hashes, rejected_pairs


def _persist_ingestor_batch(
    conn: sqlite3.Connection,
    *,
    ingestor_id: str,
    started_at: str,
    finished_at: str,
    offers: list[JobOffer],
    active_tracks: list[TrackProfile],
    error_message: str | None,
    warning_message: str | None = None,
    user_id: str = DEFAULT_USER_ID,
    now_utc: datetime | None = None,
) -> IngestorRunSummary:
    if error_message is not None:
        status = ScraperRunStatus.ERROR
        with write_transaction(conn):
            conn.execute(
                """
                INSERT INTO scraper_runs
                    (user_id, ingestor_id, status, started_at, finished_at, items_fetched,
                     items_new, error_message)
                VALUES (?, ?, ?, ?, ?, 0, 0, ?);
                """,
                (user_id, ingestor_id, status.value, started_at, finished_at, error_message),
            )
        return IngestorRunSummary(
            ingestor_id=ingestor_id,
            status=status.value,
            items_fetched=0,
            items_new=0,
            prefilter_passed=0,
            error_message=error_message,
        )

    ref_now = _normalize_utc(now_utc)
    rejected_hashes, rejected_pairs = _load_permanent_rejects(conn, user_id)

    items_new = 0
    prefilter_passed = 0
    skipped_rejected = 0
    with write_transaction(conn):
        for offer in offers:
            if (
                offer.dedup_hash in rejected_hashes
                or (offer.source_id, offer.external_id) in rejected_pairs
            ):
                skipped_rejected += 1
                continue

            candidate_tracks = [
                track
                for track in active_tracks
                if not track.ingestors or ingestor_id in track.ingestors
            ]
            eligible_tracks = [
                track
                for track in candidate_tracks
                if not (
                    track.lexical_scoring.enforce_max_active_days
                    and _is_offer_expired(
                        offer.published_at,
                        offer.ingested_at,
                        max_active_days=track.lexical_scoring.max_active_days,
                        now_utc=ref_now,
                    )
                )
            ]
            if candidate_tracks and not eligible_tracks:
                continue

            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO jobs (
                    source_id, external_id, dedup_hash, title, company, url,
                    location, work_mode, salary_min, salary_max, currency,
                    description_raw, published_at, ingested_at, raw_payload_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    offer.source_id,
                    offer.external_id,
                    offer.dedup_hash,
                    offer.title,
                    offer.company,
                    offer.url,
                    offer.location,
                    offer.work_mode.value if offer.work_mode else None,
                    offer.salary_min,
                    offer.salary_max,
                    offer.currency,
                    offer.description_raw,
                    offer.published_at.isoformat() if offer.published_at else None,
                    offer.ingested_at.isoformat(),
                    json.dumps(offer.raw_payload, ensure_ascii=False, default=str),
                ),
            )
            if cursor.rowcount > 0:
                items_new += 1

            row = conn.execute(
                "SELECT id FROM jobs WHERE dedup_hash = ? OR (source_id = ? AND external_id = ?);",
                (offer.dedup_hash, offer.source_id, offer.external_id),
            ).fetchone()
            if row is None:
                continue
            job_id = int(row["id"])

            for track in eligible_tracks:
                result = _upsert_job_match(
                    conn,
                    job_id=job_id,
                    offer=offer,
                    track=track,
                    user_id=user_id,
                    now_utc=ref_now,
                )
                if result.passed:
                    prefilter_passed += 1

        status = ScraperRunStatus.SUCCESS if offers else ScraperRunStatus.ZERO_RESULTS
        conn.execute(
            """
            INSERT INTO scraper_runs
                (user_id, ingestor_id, status, started_at, finished_at, items_fetched,
                 items_new, error_message)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                user_id,
                ingestor_id,
                status.value,
                started_at,
                finished_at,
                len(offers),
                items_new,
                warning_message,
            ),
        )

    return IngestorRunSummary(
        ingestor_id=ingestor_id,
        status=status.value,
        items_fetched=len(offers),
        items_new=items_new,
        prefilter_passed=prefilter_passed,
        error_message=warning_message,
        skipped_rejected=skipped_rejected,
    )


def _evaluate_dry_run_batch(
    *,
    ingestor_id: str,
    offers: list[JobOffer],
    seen_hashes: set[str],
    active_tracks: list[TrackProfile],
    error_message: str | None,
    warning_message: str | None = None,
    now_utc: datetime | None = None,
) -> IngestorRunSummary:
    if error_message is not None:
        return IngestorRunSummary(
            ingestor_id=ingestor_id,
            status=ScraperRunStatus.ERROR.value,
            items_fetched=0,
            items_new=0,
            prefilter_passed=0,
            error_message=error_message,
        )

    ref_now = _normalize_utc(now_utc)
    items_new = 0
    prefilter_passed = 0
    for offer in offers:
        if offer.dedup_hash not in seen_hashes:
            seen_hashes.add(offer.dedup_hash)
            items_new += 1
        for track in active_tracks:
            if track.ingestors and ingestor_id not in track.ingestors:
                continue
            if evaluate_offer_for_track(offer, track, now_utc=ref_now).passed:
                prefilter_passed += 1

    status = ScraperRunStatus.SUCCESS if offers else ScraperRunStatus.ZERO_RESULTS
    return IngestorRunSummary(
        ingestor_id=ingestor_id,
        status=status.value,
        items_fetched=len(offers),
        items_new=items_new,
        prefilter_passed=prefilter_passed,
        error_message=warning_message,
    )


def _emit_progress(
    on_event: Callable[[PipelineProgressEvent], None] | None,
    event: PipelineProgressEvent,
) -> None:
    if on_event is not None:
        on_event(event)


def _resolve_pipeline_targets(
    bundle: RuntimeBundle,
    *,
    ingestors: list[BaseIngestor] | None,
    registry: IngestorRegistry | None,
    only_ingestors: Sequence[str] | None,
    track_id: str | None,
    track_ids: Sequence[str] | None = None,
) -> tuple[list[BaseIngestor], list[TrackProfile]]:
    selected_ids = _resolve_requested_track_ids(bundle, track_id=track_id, track_ids=track_ids)
    if selected_ids is not None:
        active_tracks = [bundle.tracks[tid] for tid in selected_ids]
    else:
        active_tracks = [t for t in bundle.tracks.values() if t.enabled]

    active_registry = registry or default_registry()
    resolved_ingestors = (
        list(ingestors)
        if ingestors is not None
        else active_registry.build_enabled(bundle.config, bundle.env)
    )
    if only_ingestors is not None:
        allowed = {item.strip() for item in only_ingestors if item.strip()}
        resolved_ingestors = [ing for ing in resolved_ingestors if ing.ingestor_id in allowed]
    elif selected_ids is not None and active_tracks and all(t.ingestors for t in active_tracks):
        allowed = {ing_id for t in active_tracks for ing_id in t.ingestors}
        resolved_ingestors = [ing for ing in resolved_ingestors if ing.ingestor_id in allowed]

    return resolved_ingestors, active_tracks


def run_ingestion_pipeline(
    bundle: RuntimeBundle,
    *,
    dry_run: bool = False,
    ingestors: list[BaseIngestor] | None = None,
    registry: IngestorRegistry | None = None,
    healthchecks_client: HealthchecksClient | None = None,
    only_ingestors: Sequence[str] | None = None,
    track_id: str | None = None,
    track_ids: Sequence[str] | None = None,
    clean_before: bool = True,
    recalculate_after: bool = True,
    on_event: Callable[[PipelineProgressEvent], None] | None = None,
    now_utc: datetime | None = None,
) -> PipelineReport:
    """Run enabled ingestors (outside DB transactions), deduplicate, clean, and score."""
    resolved_ingestors, active_tracks = _resolve_pipeline_targets(
        bundle,
        ingestors=ingestors,
        registry=registry,
        only_ingestors=only_ingestors,
        track_id=track_id,
        track_ids=track_ids,
    )
    ref_now = _normalize_utc(now_utc)
    total_ingestors = len(resolved_ingestors)

    hc: HealthchecksClient | None = None
    if not dry_run:
        hc = (
            healthchecks_client
            if healthchecks_client is not None
            else HealthchecksClient(bundle.env.healthchecks_ping_url)
        )
        hc.ping_start()

    user_id = bundle.user.user_id
    conn: sqlite3.Connection | None = None
    runs: list[IngestorRunSummary] = []
    cleanup_report: CleanupReport | None = None
    recalculated_matches = 0
    dry_seen_hashes: set[str] = set()
    try:
        if not dry_run:
            conn = init_db(bundle.env.jobhunter_db_path)
            sync_user_to_db(conn, bundle.user)
            sync_tracks_to_db(conn, bundle.tracks, user_id=user_id)
            if clean_before:
                cleanup_report = _clean_expired_jobs_conn(
                    conn,
                    bundle,
                    track_id=track_id,
                    track_ids=track_ids,
                    now_utc=ref_now,
                )
                _emit_progress(
                    on_event,
                    PipelineProgressEvent(
                        stage="cleaning",
                        message=(
                            f"Limpieza completada: {cleanup_report.removed_matches} vencidas "
                            f"eliminadas, {cleanup_report.protected_kept} protegidas."
                        ),
                        current=0,
                        total=total_ingestors,
                        metrics={
                            "removed_matches": cleanup_report.removed_matches,
                            "removed_orphan_jobs": cleanup_report.removed_orphan_jobs,
                            "protected_kept": cleanup_report.protected_kept,
                        },
                    ),
                )

        for idx, ingestor in enumerate(resolved_ingestors, start=1):
            _emit_progress(
                on_event,
                PipelineProgressEvent(
                    stage="scraping",
                    message=f"Buscando en {ingestor.ingestor_id} ({idx}/{total_ingestors})...",
                    ingestor_id=ingestor.ingestor_id,
                    current=idx,
                    total=total_ingestors,
                ),
            )
            started_at = _utc_iso_now()
            offers: list[JobOffer] = []
            error_message: str | None = None
            # Network/ingestor I/O strictly OUTSIDE any SQLite transaction
            try:
                ingestor.set_active_tracks(active_tracks)
                offers = ingestor.fetch()
            except Exception as exc:  # noqa: BLE001
                error_message = f"{type(exc).__name__}: {exc}"
            finished_at = _utc_iso_now()

            raw_warning = getattr(ingestor, "last_run_warning", None)
            warning_message = (
                raw_warning.strip()
                if isinstance(raw_warning, str) and raw_warning.strip()
                else None
            )
            if error_message is None and warning_message and not offers:
                error_message = warning_message
                warning_message = None

            if dry_run or conn is None:
                summary = _evaluate_dry_run_batch(
                    ingestor_id=ingestor.ingestor_id,
                    offers=offers,
                    seen_hashes=dry_seen_hashes,
                    active_tracks=active_tracks,
                    error_message=error_message,
                    warning_message=warning_message,
                    now_utc=ref_now,
                )
            else:
                summary = _persist_ingestor_batch(
                    conn,
                    ingestor_id=ingestor.ingestor_id,
                    started_at=started_at,
                    finished_at=finished_at,
                    offers=offers,
                    active_tracks=active_tracks,
                    error_message=error_message,
                    warning_message=warning_message,
                    user_id=user_id,
                    now_utc=ref_now,
                )
            runs.append(summary)

            if summary.status == ScraperRunStatus.ERROR.value:
                done_message = f"{ingestor.ingestor_id}: error ({summary.error_message})"
                done_error: str | None = summary.error_message
                done_warning: str | None = None
            elif summary.error_message:
                done_message = (
                    f"{ingestor.ingestor_id}: {summary.items_fetched} leídas, "
                    f"{summary.items_new} nuevas, {summary.prefilter_passed} aptas "
                    f"(aviso: {summary.error_message})"
                )
                done_error = None
                done_warning = summary.error_message
            else:
                done_message = (
                    f"{ingestor.ingestor_id}: {summary.items_fetched} leídas, "
                    f"{summary.items_new} nuevas, {summary.prefilter_passed} aptas."
                )
                done_error = None
                done_warning = None

            _emit_progress(
                on_event,
                PipelineProgressEvent(
                    stage="ingestor_done",
                    message=done_message,
                    ingestor_id=ingestor.ingestor_id,
                    current=idx,
                    total=total_ingestors,
                    metrics={
                        "status": summary.status,
                        "fetched": summary.items_fetched,
                        "new": summary.items_new,
                        "passed": summary.prefilter_passed,
                        "skipped_rejected": summary.skipped_rejected,
                        "error": done_error,
                        "warning": done_warning,
                    },
                ),
            )

        if not dry_run and conn is not None and recalculate_after:
            recalculated_matches = _recalculate_lexical_scores_conn(
                conn,
                bundle,
                track_id=track_id,
                track_ids=track_ids,
                now_utc=ref_now,
            )
            _emit_progress(
                on_event,
                PipelineProgressEvent(
                    stage="recalculating",
                    message=f"Puntajes recalculados ({recalculated_matches} coincidencias).",
                    current=total_ingestors,
                    total=total_ingestors,
                    metrics={"recalculated_matches": recalculated_matches},
                ),
            )
    except BaseException as exc:
        _emit_progress(
            on_event,
            PipelineProgressEvent(
                stage="error",
                message=f"{type(exc).__name__}: {exc}",
                current=len(runs),
                total=total_ingestors,
            ),
        )
        if hc is not None:
            hc.ping_fail(f"pipeline_error={type(exc).__name__}")
        raise
    finally:
        if conn is not None:
            conn.close()

    report = PipelineReport(
        dry_run=dry_run,
        tracks_active=len(active_tracks),
        runs=runs,
        cleanup=cleanup_report,
        recalculated_matches=recalculated_matches,
    )
    _emit_progress(
        on_event,
        PipelineProgressEvent(
            stage="done",
            message=(
                f"Búsqueda finalizada: {report.total_fetched} leídas, {report.total_new} nuevas."
            ),
            current=total_ingestors,
            total=total_ingestors,
            metrics={
                "total_fetched": report.total_fetched,
                "total_new": report.total_new,
                "recalculated_matches": recalculated_matches,
                "removed_matches": cleanup_report.removed_matches if cleanup_report else 0,
                "protected_kept": cleanup_report.protected_kept if cleanup_report else 0,
            },
        ),
    )
    if hc is not None:
        failed_ids = [r.ingestor_id for r in runs if r.status == ScraperRunStatus.ERROR.value]
        if failed_ids:
            hc.ping_fail(
                f"failed_ingestors={','.join(failed_ids)} "
                f"fetched={report.total_fetched} new={report.total_new}"
            )
        else:
            hc.ping_success(
                f"tracks={report.tracks_active} "
                f"fetched={report.total_fetched} new={report.total_new}"
            )

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run job-hunter ingestion & $0 prefilter pipeline")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run ingestors and prefiltering without writing to SQLite.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Optional override path to config.yaml.",
    )
    args = parser.parse_args(argv)

    env = EnvSettings()
    if args.config is not None:
        env = env.model_copy(
            update={
                "jobhunter_config_path": args.config,
                "jobhunter_data_dir": args.config.parent,
            }
        )

    bundle = load_runtime_bundle(env)
    report = run_ingestion_pipeline(bundle, dry_run=args.dry_run)
    print(report.to_json())
    return 0


if __name__ == "__main__":
    sys.exit(main())
