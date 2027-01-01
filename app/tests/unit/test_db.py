import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app.shared.db import apply_migrations, connect_db, init_db, write_transaction


def test_connect_db_enforces_required_pragmas(tmp_path: Path) -> None:
    conn = connect_db(tmp_path / "jobs.sqlite")
    try:
        assert conn.execute("PRAGMA journal_mode;").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA synchronous;").fetchone()[0] == 1  # NORMAL
        assert conn.execute("PRAGMA busy_timeout;").fetchone()[0] == 30000
        assert conn.execute("PRAGMA foreign_keys;").fetchone()[0] == 1
    finally:
        conn.close()


def test_apply_migrations_is_idempotent_and_creates_core_tables(tmp_path: Path) -> None:
    conn = connect_db(tmp_path / "jobs.sqlite")
    try:
        first = apply_migrations(conn)
        second = apply_migrations(conn)
        assert first == [
            "001_initial_schema.sql",
            "002_lexical_score.sql",
            "003_users.sql",
            "004_cv_variants.sql",
            "005_cv_qa_warnings.sql",
            "006_offer_chat.sql",
        ]
        assert second == []

        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
        }
        assert {
            "schema_migrations",
            "users",
            "tracks",
            "jobs",
            "job_matches",
            "applications",
            "permanent_rejects",
            "scraper_runs",
        } <= tables
    finally:
        conn.close()


def test_write_transaction_rolls_back_on_error_and_enforces_fk(tmp_path: Path) -> None:
    conn = init_db(tmp_path / "jobs.sqlite")
    try:
        with pytest.raises(RuntimeError), write_transaction(conn):
            conn.execute(
                "INSERT INTO tracks (track_id, display_name, enabled, config_hash, updated_at) "
                "VALUES ('sample-track', 'Sample', 1, 'h1', '2026-01-01T00:00:00Z')"
            )
            raise RuntimeError("abort mid-tx")

        count = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
        assert count == 0

        # Foreign key must reject job_match for nonexistent job_id/track_id
        with pytest.raises(sqlite3.IntegrityError), write_transaction(conn):
            conn.execute(
                "INSERT INTO job_matches (job_id, track_id, prefilter_passed) "
                "VALUES (999, 'missing', 1)"
            )
    finally:
        conn.close()


def test_sqlite_concurrent_writers_and_readers_under_wal(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent.sqlite"
    setup_conn = init_db(db_path)
    setup_conn.close()

    workers = 6
    writes_per_worker = 25

    def writer(worker_id: int) -> int:
        conn = connect_db(db_path)
        try:
            for i in range(writes_per_worker):
                with write_transaction(conn):
                    conn.execute(
                        "INSERT INTO scraper_runs "
                        "(ingestor_id, status, started_at, items_fetched, items_new) "
                        "VALUES (?, 'success', '2026-01-01T00:00:00Z', ?, ?)",
                        (f"ingestor-{worker_id}", i, 1),
                    )
            return writes_per_worker
        finally:
            conn.close()

    def reader() -> int:
        conn = connect_db(db_path)
        try:
            total = 0
            for _ in range(50):
                row = conn.execute("SELECT COUNT(*) FROM scraper_runs").fetchone()
                total = max(total, int(row[0]))
            return total
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=workers + 2) as pool:
        write_futs = [pool.submit(writer, wid) for wid in range(workers)]
        read_futs = [pool.submit(reader) for _ in range(2)]
        assert sum(f.result() for f in write_futs) == workers * writes_per_worker
        for rf in read_futs:
            assert rf.result() >= 0

    verify_conn = connect_db(db_path)
    try:
        total_rows = verify_conn.execute("SELECT COUNT(*) FROM scraper_runs").fetchone()[0]
        assert total_rows == workers * writes_per_worker
    finally:
        verify_conn.close()
