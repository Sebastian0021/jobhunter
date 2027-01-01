from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from app.backend.ingestors.base import BaseIngestor, compute_dedup_hash
from app.backend.pipeline import (
    recalculate_lexical_scores,
    run_ingestion_pipeline,
    sync_tracks_to_db,
    sync_user_to_db,
)
from app.hermes.profiles import (
    PiiViolationError,
    save_master_facts_yaml,
    save_track_profile_yaml,
    save_user_profile_yaml,
    update_env_vars,
)
from app.shared.config import (
    DEFAULT_USER_ID,
    EnvSettings,
    list_user_profiles,
    load_pii_for_user,
    load_runtime_bundle,
    load_user_bundle,
)
from app.shared.contracts import JobOffer, UserProfile
from app.shared.db import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations,
    connect_db,
    init_db,
    write_transaction,
)


class _StaticIngestor(BaseIngestor):
    def __init__(self, ingestor_id: str, offers: list[JobOffer]) -> None:
        self._ingestor_id = ingestor_id
        self._offers = offers

    @property
    def ingestor_id(self) -> str:
        return self._ingestor_id

    def fetch(self) -> list[JobOffer]:
        return list(self._offers)


def test_migration_003_on_fresh_db_creates_multi_user_schema(tmp_path: Path) -> None:
    conn = init_db(tmp_path / "fresh.sqlite")
    try:
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
        }
        assert {"users", "tracks", "jobs", "job_matches", "applications", "permanent_rejects"} <= (
            tables
        )
        default_user = conn.execute(
            "SELECT user_id, display_name, cv_enabled, default_max_active_days "
            "FROM users WHERE user_id = ?;",
            (DEFAULT_USER_ID,),
        ).fetchone()
        assert default_user is not None
        assert default_user["cv_enabled"] == 1
        assert default_user["default_max_active_days"] == 14

        track_cols = {row["name"] for row in conn.execute("PRAGMA table_info(tracks);").fetchall()}
        assert {"user_id", "track_id", "is_default"} <= track_cols

        scraper_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(scraper_runs);").fetchall()
        }
        assert "user_id" in scraper_cols

        assert conn.execute("PRAGMA foreign_keys;").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
    finally:
        conn.close()


def test_migration_003_preserves_existing_phase6_rows_under_default_user(tmp_path: Path) -> None:
    # Prepare a temporary migrations folder containing only 001 + 002 (Phase 6 state).
    phase6_migrations = tmp_path / "migs_phase6"
    phase6_migrations.mkdir()
    for name in ("001_initial_schema.sql", "002_lexical_score.sql"):
        shutil.copy(DEFAULT_MIGRATIONS_DIR / name, phase6_migrations / name)

    db_path = tmp_path / "phase6.sqlite"
    conn = init_db(db_path, migrations_dir=phase6_migrations)
    try:
        with write_transaction(conn):
            conn.execute(
                "INSERT INTO tracks (track_id, display_name, enabled, config_hash, updated_at) "
                "VALUES ('backend', 'Backend', 1, 'abc123', '2026-10-01T00:00:00Z');"
            )
            conn.execute(
                """
                INSERT INTO jobs (
                    source_id, external_id, dedup_hash, title, company, url,
                    description_raw, ingested_at
                )
                VALUES (
                    'src1', 'ext-1', 'hash-1', 'Python Dev', 'Acme',
                    'https://example.test/1', 'Python SQL', '2026-10-01T00:00:00Z'
                );
                """
            )
            conn.execute(
                """
                INSERT INTO job_matches (
                    job_id, track_id, prefilter_passed, lexical_score,
                    lexical_breakdown_json, score_grade, score_numeric, scored_at
                )
                VALUES (1, 'backend', 1, 78.5, '{"total_score": 78.5}', 'A', 91.0,
                        '2026-10-02T00:00:00Z');
                """
            )
            conn.execute(
                """
                INSERT INTO applications (
                    job_id, track_id, status, notes, applied_at, updated_at
                )
                VALUES (1, 'backend', 'applied', 'Sent CV', '2026-10-03T00:00:00Z',
                        '2026-10-03T00:00:00Z');
                """
            )
            conn.execute(
                """
                INSERT INTO scraper_runs (ingestor_id, status, started_at, items_fetched, items_new)
                VALUES ('src1', 'success', '2026-10-01T00:00:00Z', 5, 1);
                """
            )

        # Now apply real migrations (including 003, 004, and 005).
        newly_applied = apply_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR)
        assert newly_applied == [
            "003_users.sql",
            "004_cv_variants.sql",
            "005_cv_qa_warnings.sql",
            "006_offer_chat.sql",
        ]

        # Verify FK integrity and pragma restoration.
        assert conn.execute("PRAGMA foreign_keys;").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []

        track_row = conn.execute(
            "SELECT user_id, track_id, display_name, is_default FROM tracks;"
        ).fetchone()
        assert track_row is not None
        assert track_row["user_id"] == DEFAULT_USER_ID
        assert track_row["track_id"] == "backend"
        assert track_row["is_default"] == 0

        match_row = conn.execute(
            "SELECT user_id, job_id, track_id, lexical_score, score_grade, score_numeric "
            "FROM job_matches;"
        ).fetchone()
        assert match_row is not None
        assert match_row["user_id"] == DEFAULT_USER_ID
        assert match_row["lexical_score"] == pytest.approx(78.5)
        assert match_row["score_grade"] == "A"
        assert match_row["score_numeric"] == pytest.approx(91.0)

        app_row = conn.execute(
            "SELECT user_id, job_id, track_id, status, notes FROM applications;"
        ).fetchone()
        assert app_row is not None
        assert app_row["user_id"] == DEFAULT_USER_ID
        assert app_row["status"] == "applied"
        assert app_row["notes"] == "Sent CV"
    finally:
        conn.close()


def test_two_users_can_share_same_track_id_without_sqlite_or_disk_collision(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    users_dir = data_dir / "users"
    db_path = data_dir / "jobs.sqlite"

    user_a, path_a = save_user_profile_yaml(
        {
            "schema_version": 1,
            "user_id": "user-a",
            "display_name": "User A",
            "cv_enabled": True,
            "default_max_active_days": 14,
        },
        users_dir,
        db_path=db_path,
    )
    user_b, path_b = save_user_profile_yaml(
        {
            "schema_version": 1,
            "user_id": "user-b",
            "display_name": "User B",
            "cv_enabled": False,
            "default_max_active_days": 7,
        },
        users_dir,
        db_path=db_path,
    )
    assert path_a.is_file()
    assert path_b.is_file()
    assert (users_dir / "user-a" / "master_facts.yaml").is_file()
    assert (users_dir / "user-b" / "tracks").is_dir()

    save_master_facts_yaml(
        {
            "schema_version": 1,
            "summary_facts": [
                {
                    "evidence_id": "EVIDENCE:SUM-A1",
                    "statement": "Backend systems developer.",
                    "tags": ["backend"],
                }
            ],
        },
        users_dir / "user-a" / "master_facts.yaml",
    )
    save_master_facts_yaml(
        {
            "schema_version": 1,
            "summary_facts": [
                {
                    "evidence_id": "EVIDENCE:SUM-B1",
                    "statement": "Visual design specialist.",
                    "tags": ["design"],
                }
            ],
        },
        users_dir / "user-b" / "master_facts.yaml",
    )

    save_track_profile_yaml(
        {
            "schema_version": 1,
            "track_id": "main",
            "display_name": "User A Main",
            "enabled": True,
            "is_default": True,
            "required_keywords": ["python"],
        },
        users_dir / "user-a" / "tracks",
        db_path=db_path,
        user_id="user-a",
    )
    save_track_profile_yaml(
        {
            "schema_version": 1,
            "track_id": "main",
            "display_name": "User B Main",
            "enabled": True,
            "is_default": True,
            "required_keywords": ["figma"],
        },
        users_dir / "user-b" / "tracks",
        db_path=db_path,
        user_id="user-b",
    )

    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=data_dir / "config.yaml",
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="mock",
    )

    discovered = list_user_profiles(env)
    assert [u.user_id for u in discovered] == ["user-a", "user-b"]
    assert discovered[0] == user_a
    assert discovered[1] == user_b

    bundle_a = load_user_bundle(env, user_id="user-a")
    bundle_b = load_user_bundle(env, user_id="user-b")
    assert bundle_a.user.user_id == "user-a"
    assert bundle_b.user.user_id == "user-b"
    assert bundle_a.master_facts.all_evidence_ids() == {"EVIDENCE:SUM-A1"}
    assert bundle_b.master_facts.all_evidence_ids() == {"EVIDENCE:SUM-B1"}
    assert bundle_a.tracks["main"].required_keywords == ["python"]
    assert bundle_b.tracks["main"].required_keywords == ["figma"]

    with pytest.raises(KeyError, match="missing-user"):
        load_user_bundle(env, user_id="missing-user")

    # Run ingestion for both users against the exact same offer: jobs is shared, matches isolated.
    shared_offer = JobOffer(
        source_id="board-1",
        external_id="job-99",
        dedup_hash=compute_dedup_hash("board-1", "Python & Figma", "Studio", "https://ex.test/99"),
        title="Python & Figma Hybrid",
        company="Studio",
        url="https://ex.test/99",
        description_raw="Needs Python and Figma expertise.",
    )
    run_ingestion_pipeline(bundle_a, ingestors=[_StaticIngestor("board-1", [shared_offer])])
    run_ingestion_pipeline(bundle_b, ingestors=[_StaticIngestor("board-1", [shared_offer])])

    recalculated_b = recalculate_lexical_scores(bundle_b, track_id="main")
    assert recalculated_b == 1

    conn = connect_db(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM jobs;").fetchone()[0] == 1
        tracks_rows = conn.execute(
            "SELECT user_id, track_id, display_name, is_default FROM tracks ORDER BY user_id;"
        ).fetchall()
        assert [(r["user_id"], r["track_id"], r["is_default"]) for r in tracks_rows] == [
            ("user-a", "main", 1),
            ("user-b", "main", 1),
        ]
        matches_rows = conn.execute(
            "SELECT user_id, job_id, track_id, prefilter_passed FROM job_matches ORDER BY user_id;"
        ).fetchall()
        assert [(r["user_id"], r["track_id"], r["prefilter_passed"]) for r in matches_rows] == [
            ("user-a", "main", 1),
            ("user-b", "main", 1),
        ]
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
    finally:
        conn.close()


def test_save_user_profile_yaml_rejects_pii(tmp_path: Path) -> None:
    users_dir = tmp_path / "users"
    with pytest.raises(PiiViolationError):
        save_user_profile_yaml(
            {
                "schema_version": 1,
                "user_id": "bad-user",
                "display_name": "Contact me at person@example.org",
            },
            users_dir,
        )
    assert not (users_dir / "bad-user").exists()


def test_load_pii_for_user_prefers_user_prefixed_env_over_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    update_env_vars(
        env_file,
        {
            "CANDIDATE_FULL_NAME": "Global Fallback",
            "CANDIDATE_EMAIL": "global@example.test",
            "CANDIDATE_LOCATION": "Global City",
            "USER_USER_A_CANDIDATE_FULL_NAME": "User A Name",
            "USER_USER_A_CANDIDATE_EMAIL": "usera@example.test",
        },
    )

    # Clear process env for these vars so env_file behavior is deterministic
    for key in (
        "CANDIDATE_FULL_NAME",
        "CANDIDATE_EMAIL",
        "CANDIDATE_PHONE",
        "CANDIDATE_LOCATION",
        "USER_USER_A_CANDIDATE_FULL_NAME",
        "USER_USER_A_CANDIDATE_EMAIL",
        "USER_USER_A_CANDIDATE_PHONE",
    ):
        monkeypatch.delenv(key, raising=False)

    pii_a = load_pii_for_user("user-a", env_file=env_file)
    assert pii_a.candidate_full_name == "User A Name"
    assert pii_a.candidate_email == "usera@example.test"
    assert pii_a.candidate_location == "Global City"

    # Process environment overrides .env file for that user
    monkeypatch.setenv("USER_USER_A_CANDIDATE_PHONE", "+54 9 11 0000-1111")
    pii_a_override = load_pii_for_user("user-a", env_file=env_file)
    assert pii_a_override.candidate_phone == "+54 9 11 0000-1111"

    # Another user falls back cleanly to CANDIDATE_*
    pii_b = load_pii_for_user("user-b", env_file=env_file)
    assert pii_b.candidate_full_name == "Global Fallback"
    assert pii_b.candidate_email == "global@example.test"


def test_load_runtime_bundle_without_users_dir_stays_backwards_compatible(tmp_path: Path) -> None:
    profiles_dir = tmp_path / "profiles"
    tracks_dir = profiles_dir / "tracks"
    tracks_dir.mkdir(parents=True)
    (profiles_dir / "master_facts.yaml").write_text(
        "schema_version: 1\n"
        "summary_facts:\n"
        '  - evidence_id: "EVIDENCE:SUM-1"\n'
        '    statement: "Legacy profile user."\n',
        encoding="utf-8",
    )
    (tracks_dir / "legacy-track.yaml").write_text(
        'schema_version: 1\ntrack_id: "legacy-track"\ndisplay_name: "Legacy"\nenabled: true\n',
        encoding="utf-8",
    )

    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=tmp_path,
        JOBHUNTER_CONFIG_PATH=tmp_path / "config.yaml",
        JOBHUNTER_DB_PATH=tmp_path / "jobs.sqlite",
        LLM_PROVIDER="mock",
    )
    assert list_user_profiles(env) == []

    bundle = load_runtime_bundle(env)
    assert bundle.user.user_id == DEFAULT_USER_ID
    assert "legacy-track" in bundle.tracks
    assert bundle.master_facts.all_evidence_ids() == {"EVIDENCE:SUM-1"}


def test_sync_user_and_tracks_to_db_enforces_user_fk(tmp_path: Path) -> None:
    conn = init_db(tmp_path / "fk.sqlite")
    try:
        user = UserProfile(user_id="alice", display_name="Alice", cv_enabled=True)
        sync_user_to_db(conn, user)
        row = conn.execute(
            "SELECT user_id, display_name, cv_enabled FROM users WHERE user_id = 'alice';"
        ).fetchone()
        assert row is not None
        assert row["display_name"] == "Alice"

        # Invalid user_id in permanent_rejects must fail FK check
        with pytest.raises(sqlite3.IntegrityError), write_transaction(conn):
            conn.execute(
                "INSERT INTO permanent_rejects (user_id, dedup_hash, rejected_at) "
                "VALUES ('ghost', 'h1', '2026-10-01T00:00:00Z');"
            )

        assert sync_tracks_to_db(conn, {}, user_id="alice") == 0
    finally:
        conn.close()
