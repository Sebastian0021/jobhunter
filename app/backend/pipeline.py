"""Ingestion pipeline: fetch outside DB tx, deduplicate, log scraper_runs, prefilter."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from app.backend.ingestors import BaseIngestor, IngestorRegistry, default_registry
from app.backend.observability.healthchecks import HealthchecksClient
from app.backend.prefilter import PrefilterResult, evaluate_offer_for_track
from app.shared.config import DEFAULT_USER_ID, EnvSettings, RuntimeBundle, load_runtime_bundle
from app.shared.contracts import JobOffer, ScraperRunStatus, TrackProfile, UserProfile, WorkMode
from app.shared.db import init_db, write_transaction


def _utc_iso_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class IngestorRunSummary:
    ingestor_id: str
    status: str
    items_fetched: int
    items_new: int
    prefilter_passed: int
    error_message: str | None = None


@dataclass(frozen=True)
class PipelineReport:
    dry_run: bool
    tracks_active: int
    runs: list[IngestorRunSummary] = field(default_factory=list)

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
) -> PrefilterResult:
    """Evaluate and upsert lexical score/breakdown without overwriting LLM evaluation columns."""
    result = evaluate_offer_for_track(offer, track, now_utc=now_utc)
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
            1 if result.passed else 0,
            result.lexical_score,
            result.breakdown.model_dump_json(),
            json.dumps(result.matched_keywords, ensure_ascii=False),
            json.dumps(result.missing_keywords, ensure_ascii=False),
            result.reason,
        ),
    )
    return result


def recalculate_lexical_scores(
    bundle: RuntimeBundle,
    *,
    track_id: str | None = None,
    now_utc: datetime | None = None,
) -> int:
    """Re-evaluate existing job_matches lexical scores without touching LLM columns."""
    if track_id is not None:
        track = bundle.tracks.get(track_id)
        if track is None:
            msg = f"Unknown track_id {track_id!r}"
            raise KeyError(msg)
        target_tracks = [track]
    else:
        target_tracks = [t for t in bundle.tracks.values() if t.enabled]

    if not target_tracks:
        return 0

    user_id = bundle.user.user_id
    conn = init_db(bundle.env.jobhunter_db_path)
    updated = 0
    try:
        sync_user_to_db(conn, bundle.user)
        sync_tracks_to_db(conn, bundle.tracks, user_id=user_id)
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
                    )
                    updated += 1
    finally:
        conn.close()
    return updated


def _persist_ingestor_batch(
    conn: sqlite3.Connection,
    *,
    ingestor_id: str,
    started_at: str,
    finished_at: str,
    offers: list[JobOffer],
    active_tracks: list[TrackProfile],
    error_message: str | None,
    user_id: str = DEFAULT_USER_ID,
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

    items_new = 0
    prefilter_passed = 0
    with write_transaction(conn):
        for offer in offers:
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

            for track in active_tracks:
                if track.ingestors and ingestor_id not in track.ingestors:
                    continue
                result = _upsert_job_match(
                    conn,
                    job_id=job_id,
                    offer=offer,
                    track=track,
                    user_id=user_id,
                )
                if result.passed:
                    prefilter_passed += 1

        status = ScraperRunStatus.SUCCESS if offers else ScraperRunStatus.ZERO_RESULTS
        conn.execute(
            """
            INSERT INTO scraper_runs
                (user_id, ingestor_id, status, started_at, finished_at, items_fetched, items_new)
            VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (user_id, ingestor_id, status.value, started_at, finished_at, len(offers), items_new),
        )

    return IngestorRunSummary(
        ingestor_id=ingestor_id,
        status=status.value,
        items_fetched=len(offers),
        items_new=items_new,
        prefilter_passed=prefilter_passed,
    )


def _evaluate_dry_run_batch(
    *,
    ingestor_id: str,
    offers: list[JobOffer],
    seen_hashes: set[str],
    active_tracks: list[TrackProfile],
    error_message: str | None,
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

    items_new = 0
    prefilter_passed = 0
    for offer in offers:
        if offer.dedup_hash not in seen_hashes:
            seen_hashes.add(offer.dedup_hash)
            items_new += 1
        for track in active_tracks:
            if track.ingestors and ingestor_id not in track.ingestors:
                continue
            if evaluate_offer_for_track(offer, track).passed:
                prefilter_passed += 1

    status = ScraperRunStatus.SUCCESS if offers else ScraperRunStatus.ZERO_RESULTS
    return IngestorRunSummary(
        ingestor_id=ingestor_id,
        status=status.value,
        items_fetched=len(offers),
        items_new=items_new,
        prefilter_passed=prefilter_passed,
    )


def run_ingestion_pipeline(
    bundle: RuntimeBundle,
    *,
    dry_run: bool = False,
    ingestors: list[BaseIngestor] | None = None,
    registry: IngestorRegistry | None = None,
    healthchecks_client: HealthchecksClient | None = None,
) -> PipelineReport:
    """Run all enabled ingestors (outside DB transactions), deduplicate, and prefilter."""
    active_registry = registry or default_registry()
    resolved_ingestors = (
        ingestors
        if ingestors is not None
        else active_registry.build_enabled(bundle.config, bundle.env)
    )
    active_tracks = [t for t in bundle.tracks.values() if t.enabled]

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
    dry_seen_hashes: set[str] = set()
    try:
        if not dry_run:
            conn = init_db(bundle.env.jobhunter_db_path)
            sync_user_to_db(conn, bundle.user)
            sync_tracks_to_db(conn, bundle.tracks, user_id=user_id)

        for ingestor in resolved_ingestors:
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

            if dry_run or conn is None:
                runs.append(
                    _evaluate_dry_run_batch(
                        ingestor_id=ingestor.ingestor_id,
                        offers=offers,
                        seen_hashes=dry_seen_hashes,
                        active_tracks=active_tracks,
                        error_message=error_message,
                    )
                )
            else:
                runs.append(
                    _persist_ingestor_batch(
                        conn,
                        ingestor_id=ingestor.ingestor_id,
                        started_at=started_at,
                        finished_at=finished_at,
                        offers=offers,
                        active_tracks=active_tracks,
                        error_message=error_message,
                        user_id=user_id,
                    )
                )
    except BaseException as exc:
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
