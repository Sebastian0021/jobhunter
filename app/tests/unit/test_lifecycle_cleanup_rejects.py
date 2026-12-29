from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.backend.ingestors.base import BaseIngestor, compute_dedup_hash
from app.backend.pipeline import (
    PROTECTED_APPLICATION_STATUSES,
    CleanupReport,
    PipelineProgressEvent,
    add_manual_offer,
    clean_expired_jobs,
    reject_job_permanently,
    run_ingestion_pipeline,
)
from app.hermes.profiles import (
    save_app_config_yaml,
    save_master_facts_yaml,
    save_track_profile_yaml,
    save_user_profile_yaml,
)
from app.shared.config import EnvSettings, RuntimeBundle, load_user_bundle
from app.shared.contracts import (
    AppYamlConfig,
    HermesConfig,
    JobOffer,
    LexicalScoringConfig,
    TrackProfile,
    WorkMode,
)
from app.shared.db import init_db, write_transaction


class _RecordingIngestor(BaseIngestor):
    def __init__(self, ingestor_id: str, offers: list[JobOffer]) -> None:
        self._ingestor_id = ingestor_id
        self._offers = list(offers)
        self.fetch_calls = 0

    @property
    def ingestor_id(self) -> str:
        return self._ingestor_id

    def fetch(self) -> list[JobOffer]:
        self.fetch_calls += 1
        return list(self._offers)


def _make_offer(
    source_id: str,
    external_id: str,
    title: str,
    *,
    company: str = "Acme",
    description: str = "Python FastAPI backend engineer",
    published_at: datetime | None = None,
    ingested_at: datetime | None = None,
) -> JobOffer:
    url = f"https://jobs.example.test/{source_id}/{external_id}"
    kwargs: dict[str, object] = {}
    if ingested_at is not None:
        kwargs["ingested_at"] = ingested_at
    return JobOffer(
        source_id=source_id,
        external_id=external_id,
        dedup_hash=compute_dedup_hash(source_id, title, company, url),
        title=title,
        company=company,
        url=url,
        location="Remote",
        work_mode=WorkMode.REMOTE,
        description_raw=description,
        published_at=published_at,
        **kwargs,
    )


def _setup_multi_user_workspace(
    tmp_path: Path,
    users_tracks: dict[str, list[TrackProfile]],
) -> tuple[EnvSettings, dict[str, RuntimeBundle]]:
    data_dir = tmp_path / "data"
    users_dir = data_dir / "users"
    config_path = data_dir / "config.yaml"
    db_path = data_dir / "jobs.sqlite"

    cfg = AppYamlConfig(
        app={"timezone": "UTC", "data_dir": str(data_dir)},
        hermes=HermesConfig(provider="mock"),
        ingestors=[],
    )
    save_app_config_yaml(cfg.model_dump(mode="json"), config_path)

    for uid, tracks in users_tracks.items():
        save_user_profile_yaml(
            {
                "schema_version": 1,
                "user_id": uid,
                "display_name": uid.title(),
                "cv_enabled": True,
                "default_max_active_days": 7,
            },
            users_dir,
            db_path=db_path,
        )
        save_master_facts_yaml(
            {
                "schema_version": 1,
                "summary_facts": [
                    {
                        "evidence_id": f"EVIDENCE:SUM-{uid.upper().replace('-', '')}",
                        "statement": "Engineer profile.",
                        "tags": ["backend"],
                    }
                ],
            },
            users_dir / uid / "master_facts.yaml",
        )
        for track in tracks:
            save_track_profile_yaml(
                track.model_dump(mode="json"),
                users_dir / uid / "tracks",
                db_path=db_path,
                user_id=uid,
            )

    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=config_path,
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="mock",
    )
    bundles = {uid: load_user_bundle(env, user_id=uid) for uid in users_tracks}
    return env, bundles


def _make_track(
    track_id: str = "backend",
    *,
    max_active_days: int = 7,
    enforce_max_active_days: bool = False,
    ingestors: list[str] | None = None,
) -> TrackProfile:
    return TrackProfile(
        track_id=track_id,
        display_name=f"Track {track_id}",
        enabled=True,
        is_default=True,
        ingestors=ingestors or [],
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 8.0, "fastapi": 5.0},
            max_active_days=max_active_days,
            enforce_max_active_days=enforce_max_active_days,
        ),
    )


def _insert_application(
    db_path: Path,
    *,
    user_id: str,
    job_id: int,
    track_id: str,
    status: str,
) -> None:
    conn = init_db(db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                """
                INSERT INTO applications (user_id, job_id, track_id, status, updated_at)
                VALUES (?, ?, ?, ?, '2026-12-28T00:00:00Z');
                """,
                (user_id, job_id, track_id, status),
            )
    finally:
        conn.close()


def test_clean_expired_jobs_deletes_ignored_by_published_at_and_protects_kanban_statuses(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    env, bundles = _setup_multi_user_workspace(
        tmp_path,
        {"user-a": [_make_track("backend", max_active_days=7)]},
    )
    bundle = bundles["user-a"]

    offers = [
        # Expired by published_at even though ingested today (no app, new, rejected)
        _make_offer(
            "indeed",
            "exp-none",
            "Expired None",
            published_at=now - timedelta(days=10),
            ingested_at=now,
        ),
        _make_offer(
            "indeed",
            "exp-new",
            "Expired New",
            published_at=now - timedelta(days=10),
            ingested_at=now,
        ),
        _make_offer(
            "indeed",
            "exp-rej",
            "Expired Rej",
            published_at=now - timedelta(days=10),
            ingested_at=now,
        ),
        # Expired by fallback ingested_at (no published_at)
        _make_offer(
            "indeed",
            "exp-nodate",
            "Expired No Date",
            published_at=None,
            ingested_at=now - timedelta(days=10),
        ),
        # Fresh active offer
        _make_offer(
            "indeed",
            "fresh-ok",
            "Fresh Offer",
            published_at=now - timedelta(days=3),
            ingested_at=now,
        ),
    ]
    for status in sorted(PROTECTED_APPLICATION_STATUSES):
        offers.append(
            _make_offer(
                "indeed",
                f"prot-{status}",
                f"Protected {status}",
                published_at=now - timedelta(days=40),
                ingested_at=now,
            )
        )

    run_ingestion_pipeline(
        bundle,
        ingestors=[_RecordingIngestor("indeed", offers)],
        clean_before=False,
        recalculate_after=False,
        now_utc=now,
    )

    conn = init_db(env.jobhunter_db_path)
    try:
        ids = {
            row["external_id"]: int(row["id"])
            for row in conn.execute("SELECT id, external_id FROM jobs;").fetchall()
        }
    finally:
        conn.close()

    _insert_application(
        env.jobhunter_db_path,
        user_id="user-a",
        job_id=ids["exp-new"],
        track_id="backend",
        status="new",
    )
    _insert_application(
        env.jobhunter_db_path,
        user_id="user-a",
        job_id=ids["exp-rej"],
        track_id="backend",
        status="rejected",
    )
    for status in sorted(PROTECTED_APPLICATION_STATUSES):
        _insert_application(
            env.jobhunter_db_path,
            user_id="user-a",
            job_id=ids[f"prot-{status}"],
            track_id="backend",
            status=status,
        )

    report = clean_expired_jobs(bundle, now_utc=now)
    assert isinstance(report, CleanupReport)
    assert report.user_id == "user-a"
    assert report.removed_matches == 4
    assert report.removed_orphan_jobs == 4
    assert report.protected_kept == len(PROTECTED_APPLICATION_STATUSES)

    conn = init_db(env.jobhunter_db_path)
    try:
        remaining_ext_ids = {
            row["external_id"] for row in conn.execute("SELECT external_id FROM jobs;").fetchall()
        }
        assert "exp-none" not in remaining_ext_ids
        assert "exp-new" not in remaining_ext_ids
        assert "exp-rej" not in remaining_ext_ids
        assert "exp-nodate" not in remaining_ext_ids
        assert "fresh-ok" in remaining_ext_ids
        for status in PROTECTED_APPLICATION_STATUSES:
            assert f"prot-{status}" in remaining_ext_ids

        # Verify override removes the 3-day-old offer when max_days_override=2
    finally:
        conn.close()

    override_report = clean_expired_jobs(bundle, max_days_override=2, now_utc=now)
    assert override_report.removed_matches == 1
    assert override_report.removed_orphan_jobs == 1
    assert override_report.protected_kept == len(PROTECTED_APPLICATION_STATUSES)


def test_clean_expired_jobs_isolates_users_and_preserves_other_user_applied_job(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    env, bundles = _setup_multi_user_workspace(
        tmp_path,
        {
            "user-a": [_make_track("main", max_active_days=7)],
            "user-b": [_make_track("main", max_active_days=7)],
        },
    )
    shared_old_offer = _make_offer(
        "indeed",
        "shared-old",
        "Shared Old Role",
        published_at=now - timedelta(days=20),
        ingested_at=now,
    )
    run_ingestion_pipeline(
        bundles["user-a"],
        ingestors=[_RecordingIngestor("indeed", [shared_old_offer])],
        clean_before=False,
        recalculate_after=False,
        now_utc=now,
    )
    run_ingestion_pipeline(
        bundles["user-b"],
        ingestors=[_RecordingIngestor("indeed", [shared_old_offer])],
        clean_before=False,
        recalculate_after=False,
        now_utc=now,
    )

    conn = init_db(env.jobhunter_db_path)
    try:
        job_id = int(
            conn.execute("SELECT id FROM jobs WHERE external_id = 'shared-old';").fetchone()["id"]
        )
    finally:
        conn.close()

    _insert_application(
        env.jobhunter_db_path, user_id="user-b", job_id=job_id, track_id="main", status="applied"
    )

    report_a = clean_expired_jobs(bundles["user-a"], now_utc=now)
    assert report_a.user_id == "user-a"
    assert report_a.removed_matches == 1
    assert report_a.removed_orphan_jobs == 0
    assert report_a.protected_kept == 0

    conn = init_db(env.jobhunter_db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM jobs WHERE id = ?;", (job_id,)).fetchone()[0] == 1
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM job_matches WHERE user_id = 'user-a' AND job_id = ?;",
                (job_id,),
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM job_matches WHERE user_id = 'user-b' AND job_id = ?;",
                (job_id,),
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT status FROM applications WHERE user_id = 'user-b' AND job_id = ?;",
                (job_id,),
            ).fetchone()["status"]
            == "applied"
        )
    finally:
        conn.close()


def test_reject_job_permanently_blocks_reingestion_only_for_that_user(tmp_path: Path) -> None:
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    env, bundles = _setup_multi_user_workspace(
        tmp_path,
        {
            "user-a": [_make_track("main", max_active_days=14)],
            "user-b": [_make_track("main", max_active_days=14)],
        },
    )
    offer = _make_offer("indeed", "job-rej-1", "Python Role", published_at=now, ingested_at=now)
    run_ingestion_pipeline(
        bundles["user-a"],
        ingestors=[_RecordingIngestor("indeed", [offer])],
        clean_before=False,
        recalculate_after=False,
        now_utc=now,
    )

    conn = init_db(env.jobhunter_db_path)
    try:
        job_id = int(
            conn.execute("SELECT id FROM jobs WHERE external_id = 'job-rej-1';").fetchone()["id"]
        )
    finally:
        conn.close()

    _insert_application(
        env.jobhunter_db_path, user_id="user-a", job_id=job_id, track_id="main", status="new"
    )

    assert reject_job_permanently(bundles["user-a"], job_id=job_id) is True
    assert reject_job_permanently(bundles["user-a"], job_id=999999) is False

    conn = init_db(env.jobhunter_db_path)
    try:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM job_matches WHERE user_id = 'user-a' AND job_id = ?;",
                (job_id,),
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM applications WHERE user_id = 'user-a' AND job_id = ?;",
                (job_id,),
            ).fetchone()[0]
            == 0
        )
        reject_row = conn.execute(
            "SELECT user_id, dedup_hash, source_id, external_id FROM permanent_rejects;"
        ).fetchone()
        assert reject_row is not None
        assert reject_row["user_id"] == "user-a"
        assert reject_row["dedup_hash"] == offer.dedup_hash
        assert reject_row["source_id"] == "indeed"
        assert reject_row["external_id"] == "job-rej-1"
    finally:
        conn.close()

    # Re-ingestion for user-a must skip the rejected offer and create no match
    report_a = run_ingestion_pipeline(
        bundles["user-a"],
        ingestors=[_RecordingIngestor("indeed", [offer])],
        clean_before=False,
        recalculate_after=False,
        now_utc=now,
    )
    assert report_a.runs[0].skipped_rejected == 1

    # Ingestion for user-b must still accept the exact same offer
    report_b = run_ingestion_pipeline(
        bundles["user-b"],
        ingestors=[_RecordingIngestor("indeed", [offer])],
        clean_before=False,
        recalculate_after=False,
        now_utc=now,
    )
    assert report_b.runs[0].skipped_rejected == 0
    assert report_b.runs[0].prefilter_passed == 1

    conn = init_db(env.jobhunter_db_path)
    try:
        assert (
            conn.execute("SELECT COUNT(*) FROM job_matches WHERE user_id = 'user-a';").fetchone()[0]
            == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) FROM job_matches WHERE user_id = 'user-b';").fetchone()[0]
            == 1
        )
    finally:
        conn.close()


def test_add_manual_offer_creates_job_and_lexical_score_match(tmp_path: Path) -> None:
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    env, bundles = _setup_multi_user_workspace(
        tmp_path,
        {
            "user-a": [
                _make_track("backend", ingestors=["indeed"]),
                _make_track("secondary", ingestors=["computrabajo"]),
            ]
        },
    )
    bundle = bundles["user-a"]

    job_id = add_manual_offer(
        bundle,
        title="Backend Python FastAPI Engineer",
        company="Manual Studio",
        url="https://manual.example.test/role-1",
        description="Building Python and FastAPI backend services.",
        location="Remote",
        published_at=now,
        track_id="backend",
    )
    assert job_id >= 1

    conn = init_db(env.jobhunter_db_path)
    try:
        job_row = conn.execute(
            "SELECT source_id, title, company FROM jobs WHERE id = ?;", (job_id,)
        ).fetchone()
        assert job_row is not None
        assert job_row["source_id"] == "manual"
        assert job_row["title"] == "Backend Python FastAPI Engineer"

        matches = conn.execute(
            "SELECT user_id, track_id, prefilter_passed, lexical_score "
            "FROM job_matches WHERE job_id = ?;",
            (job_id,),
        ).fetchall()
        assert len(matches) == 1
        assert matches[0]["user_id"] == "user-a"
        assert matches[0]["track_id"] == "backend"
        assert matches[0]["prefilter_passed"] == 1
        assert matches[0]["lexical_score"] > 0
    finally:
        conn.close()

    with pytest.raises(KeyError, match="nonexistent"):
        add_manual_offer(
            bundle,
            title="Role",
            company="Co",
            url="https://manual.example.test/role-2",
            description="Python",
            track_id="nonexistent",
        )


def test_run_ingestion_pipeline_only_ingestors_lifecycle_and_ordered_events(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    env, bundles = _setup_multi_user_workspace(
        tmp_path,
        {
            "user-a": [
                _make_track("backend", max_active_days=7, enforce_max_active_days=True),
            ]
        },
    )
    bundle = bundles["user-a"]

    # Seed an expired ignored job and an expired applied job in DB beforehand
    old_ignored = _make_offer(
        "indeed",
        "old-ignored",
        "Old Ignored Python",
        published_at=now - timedelta(days=15),
        ingested_at=now - timedelta(days=15),
    )
    old_applied = _make_offer(
        "indeed",
        "old-applied",
        "Old Applied Python",
        published_at=now - timedelta(days=30),
        ingested_at=now - timedelta(days=30),
    )
    # Seed directly with enforce disabled via manual offer or raw run before enabling?
    # Use clean_before=False on a track copy without enforce_max_active_days
    from dataclasses import replace

    seed_track = bundle.tracks["backend"].model_copy(
        update={
            "lexical_scoring": bundle.tracks["backend"].lexical_scoring.model_copy(
                update={"enforce_max_active_days": False}
            )
        }
    )
    seed_bundle = replace(bundle, tracks={"backend": seed_track})
    run_ingestion_pipeline(
        seed_bundle,
        ingestors=[_RecordingIngestor("indeed", [old_ignored, old_applied])],
        clean_before=False,
        recalculate_after=False,
        now_utc=now,
    )

    conn = init_db(env.jobhunter_db_path)
    try:
        applied_job_id = int(
            conn.execute("SELECT id FROM jobs WHERE external_id = 'old-applied';").fetchone()["id"]
        )
    finally:
        conn.close()
    _insert_application(
        env.jobhunter_db_path,
        user_id="user-a",
        job_id=applied_job_id,
        track_id="backend",
        status="applied",
    )

    fresh_indeed = _make_offer(
        "indeed",
        "fresh-indeed",
        "Fresh Python FastAPI",
        published_at=now - timedelta(days=1),
        ingested_at=now,
    )
    expired_incoming = _make_offer(
        "indeed",
        "expired-incoming",
        "Expired Incoming Python",
        published_at=now - timedelta(days=20),
        ingested_at=now,
    )
    comp_offer = _make_offer(
        "computrabajo",
        "comp-1",
        "Computrabajo Python",
        published_at=now,
        ingested_at=now,
    )

    ing_indeed = _RecordingIngestor("indeed", [fresh_indeed, expired_incoming])
    ing_comp = _RecordingIngestor("computrabajo", [comp_offer])
    events: list[PipelineProgressEvent] = []

    report = run_ingestion_pipeline(
        bundle,
        ingestors=[ing_indeed, ing_comp],
        only_ingestors=["indeed"],
        clean_before=True,
        recalculate_after=True,
        on_event=events.append,
        now_utc=now,
    )

    # Only indeed ran
    assert ing_indeed.fetch_calls == 1
    assert ing_comp.fetch_calls == 0
    assert [r.ingestor_id for r in report.runs] == ["indeed"]

    # Cleanup removed old-ignored and kept old-applied
    assert report.cleanup is not None
    assert report.cleanup.removed_matches == 1
    assert report.cleanup.protected_kept == 1

    # Incoming expired offer omitted due to enforce_max_active_days=True
    conn = init_db(env.jobhunter_db_path)
    try:
        ext_ids = {
            row["external_id"] for row in conn.execute("SELECT external_id FROM jobs;").fetchall()
        }
        assert "old-ignored" not in ext_ids
        assert "expired-incoming" not in ext_ids
        assert "comp-1" not in ext_ids
        assert "old-applied" in ext_ids
        assert "fresh-indeed" in ext_ids
    finally:
        conn.close()

    # Recalculation ran
    assert report.recalculated_matches == 2

    # Ordered events emitted cleanly
    assert [e.stage for e in events] == [
        "cleaning",
        "scraping",
        "ingestor_done",
        "recalculating",
        "done",
    ]
    assert events[0].metrics["removed_matches"] == 1
    assert events[0].metrics["protected_kept"] == 1
    assert events[1].ingestor_id == "indeed"
    assert events[1].current == 1
    assert events[1].total == 1
    assert events[2].ingestor_id == "indeed"
    assert events[2].metrics["fetched"] == 2
    assert events[2].metrics["new"] == 1
    assert events[2].metrics["passed"] == 1
    assert events[3].metrics["recalculated_matches"] == 2
    assert events[4].metrics["total_new"] == 1


def test_reject_job_permanently_removes_and_hides_across_all_tracks_of_same_user(
    tmp_path: Path,
) -> None:
    from app.backend.api.service import list_jobs

    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    env, bundles = _setup_multi_user_workspace(
        tmp_path,
        {
            "user-a": [
                _make_track("track-a", max_active_days=14),
                _make_track("track-b", max_active_days=14),
            ],
            "user-b": [_make_track("track-a", max_active_days=14)],
        },
    )
    offer = _make_offer(
        "indeed",
        "job-multitrack-rej",
        "Python Backend Role",
        published_at=now,
        ingested_at=now,
    )
    run_ingestion_pipeline(
        bundles["user-a"],
        ingestors=[_RecordingIngestor("indeed", [offer])],
        clean_before=False,
        recalculate_after=False,
        now_utc=now,
    )
    run_ingestion_pipeline(
        bundles["user-b"],
        ingestors=[_RecordingIngestor("indeed", [offer])],
        clean_before=False,
        recalculate_after=False,
        now_utc=now,
    )

    conn = init_db(env.jobhunter_db_path)
    try:
        job_id = int(
            conn.execute(
                "SELECT id FROM jobs WHERE external_id = 'job-multitrack-rej';"
            ).fetchone()["id"]
        )
    finally:
        conn.close()

    # Rejecting from track-a hides the offer across BOTH tracks of user-a
    assert reject_job_permanently(bundles["user-a"], job_id=job_id, track_id="track-a") is True

    conn = init_db(env.jobhunter_db_path)
    try:
        a_matches = conn.execute(
            "SELECT COUNT(*) FROM job_matches WHERE user_id = 'user-a' AND job_id = ?;",
            (job_id,),
        ).fetchone()[0]
        b_matches = conn.execute(
            "SELECT COUNT(*) FROM job_matches WHERE user_id = 'user-b' AND job_id = ?;",
            (job_id,),
        ).fetchone()[0]
        assert a_matches == 0
        assert b_matches == 1
    finally:
        conn.close()

    assert (
        list_jobs(
            bundles["user-a"], track_id="track-a", prefilter_only=False, scope_to_user=True
        ).total
        == 0
    )
    assert (
        list_jobs(
            bundles["user-a"], track_id="track-b", prefilter_only=False, scope_to_user=True
        ).total
        == 0
    )
    assert (
        list_jobs(
            bundles["user-b"], track_id="track-a", prefilter_only=False, scope_to_user=True
        ).total
        == 1
    )
