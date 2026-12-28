from __future__ import annotations

import os
import sqlite3
import stat
import subprocess
from pathlib import Path

import pytest

from app.hermes.cli import main as hermes_cli_main
from app.shared.backup import BackupIntegrityError, backup_sqlite_db, verify_sqlite_integrity
from app.shared.db import init_db, write_transaction

REPO_ROOT = Path(__file__).resolve().parents[3]


def _seed_wal_db(db_path: Path, count: int = 3) -> sqlite3.Connection:
    conn = init_db(db_path)
    with write_transaction(conn):
        for idx in range(count):
            conn.execute(
                """
                INSERT INTO jobs (
                    source_id, external_id, dedup_hash, title, company, url,
                    description_raw, ingested_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    "stub_board",
                    f"ext-{idx}",
                    f"hash-{idx}",
                    f"Engineer {idx}",
                    "Acme",
                    f"https://example.test/jobs/{idx}",
                    "Python SQLite",
                    "2026-12-27T12:00:00Z",
                ),
            )
    return conn


def test_backup_sqlite_db_online_under_active_wal_connection(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "jobs.sqlite"
    backup_dir = tmp_path / "data" / "backups"

    active_conn = _seed_wal_db(db_path, count=4)
    try:
        # Leave WAL active with an open connection holding a read snapshot
        active_conn.execute("SELECT COUNT(*) FROM jobs;").fetchone()
        result = backup_sqlite_db(db_path, backup_dir, keep_last=5)
    finally:
        active_conn.close()

    assert result.integrity_ok is True
    assert result.backup_path.is_file()
    assert result.size_bytes > 0
    assert result.pruned_files == []

    # File permissions must be 0600 on POSIX
    mode = stat.S_IMODE(result.backup_path.stat().st_mode)
    assert mode == 0o600

    # No leftover temp files in backup directory
    assert list(backup_dir.glob("*.tmp")) == []

    # Verify backup contents and SQLite integrity independently
    assert verify_sqlite_integrity(result.backup_path) is True
    verify_conn = sqlite3.connect(str(result.backup_path))
    try:
        row = verify_conn.execute("SELECT COUNT(*) FROM jobs;").fetchone()
        assert row is not None and row[0] == 4
    finally:
        verify_conn.close()


def test_backup_sqlite_db_rotates_old_backups_respecting_keep_last(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "jobs.sqlite"
    backup_dir = tmp_path / "data" / "backups"
    conn = _seed_wal_db(db_path, count=2)
    conn.close()

    created: list[Path] = []
    pruned_all: list[Path] = []
    for _ in range(4):
        res = backup_sqlite_db(db_path, backup_dir, keep_last=2)
        created.append(res.backup_path)
        pruned_all.extend(res.pruned_files)

    remaining = sorted(backup_dir.glob("jobs-*.sqlite"))
    assert len(remaining) == 2
    assert len(pruned_all) == 2
    assert set(remaining) == set(created[-2:])


def test_backup_sqlite_db_rejects_missing_db_and_invalid_keep_last(tmp_path: Path) -> None:
    missing = tmp_path / "missing.sqlite"
    backup_dir = tmp_path / "backups"
    with pytest.raises(FileNotFoundError):
        backup_sqlite_db(missing, backup_dir)
    assert not backup_dir.exists() or list(backup_dir.iterdir()) == []

    db_path = tmp_path / "jobs.sqlite"
    conn = _seed_wal_db(db_path, count=1)
    conn.close()
    with pytest.raises(ValueError, match="keep_last"):
        backup_sqlite_db(db_path, backup_dir, keep_last=0)


def test_backup_integrity_failure_cleans_temp_and_preserves_existing_backups(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "data" / "jobs.sqlite"
    backup_dir = tmp_path / "data" / "backups"
    conn = _seed_wal_db(db_path, count=1)
    conn.close()

    good = backup_sqlite_db(db_path, backup_dir, keep_last=2)
    assert good.backup_path.is_file()

    monkeypatch.setattr("app.shared.backup._check_connection_integrity", lambda _c: False)
    with pytest.raises(BackupIntegrityError):
        backup_sqlite_db(db_path, backup_dir, keep_last=2)

    assert good.backup_path.is_file()
    assert list(backup_dir.glob("*.tmp")) == []
    assert sorted(backup_dir.glob("jobs-*.sqlite")) == [good.backup_path]


def test_backup_cli_subcommand_and_shell_wrapper(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    db_path = data_dir / "jobs.sqlite"
    backup_dir = data_dir / "backups"
    conn = _seed_wal_db(db_path, count=2)
    conn.close()

    env_file = tmp_path / ".env"
    env_file.write_text(
        f"JOBHUNTER_DATA_DIR={data_dir}\n"
        f"JOBHUNTER_CONFIG_PATH={data_dir / 'config.yaml'}\n"
        f"JOBHUNTER_DB_PATH={db_path}\n",
        encoding="utf-8",
    )

    rc = hermes_cli_main(
        [
            "--env-file",
            str(env_file),
            "backup-db",
            "--backup-dir",
            str(backup_dir),
            "--keep-last",
            "3",
        ]
    )
    assert rc == 0
    assert len(list(backup_dir.glob("jobs-*.sqlite"))) == 1

    script = REPO_ROOT / "scripts" / "backup-db.sh"
    assert script.is_file()
    child_env = {
        **os.environ,
        "JOBHUNTER_DB_PATH": str(db_path),
        "JOBHUNTER_BACKUP_DIR": str(backup_dir),
        "JOBHUNTER_BACKUP_KEEP_LAST": "3",
    }
    res = subprocess.run(
        ["bash", str(script)],
        cwd=REPO_ROOT,
        env=child_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert len(list(backup_dir.glob("jobs-*.sqlite"))) == 2
