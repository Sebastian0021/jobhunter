"""Safe online SQLite WAL backup using sqlite3.Connection.backup() with integrity check."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.shared.config import EnvSettings
from app.shared.db import connect_db

BACKUP_PREFIX = "jobs-"
BACKUP_SUFFIX = ".sqlite"


class BackupIntegrityError(RuntimeError):
    """Raised when a newly created SQLite backup fails PRAGMA integrity_check."""


@dataclass(frozen=True)
class BackupResult:
    source_db: Path
    backup_path: Path
    size_bytes: int
    integrity_ok: bool
    pruned_files: list[Path]
    created_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_db": str(self.source_db),
            "backup_path": str(self.backup_path),
            "size_bytes": self.size_bytes,
            "integrity_ok": self.integrity_ok,
            "pruned_count": len(self.pruned_files),
            "pruned_files": [str(p) for p in self.pruned_files],
            "created_at_utc": self.created_at_utc,
        }


def _check_connection_integrity(conn: sqlite3.Connection) -> bool:
    rows = conn.execute("PRAGMA integrity_check;").fetchall()
    return len(rows) == 1 and str(rows[0][0]).lower() == "ok"


def verify_sqlite_integrity(db_path: Path) -> bool:
    """Open a SQLite file read-only and verify PRAGMA integrity_check == 'ok'."""
    if not db_path.is_file():
        return False
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30.0)
    try:
        return _check_connection_integrity(conn)
    finally:
        conn.close()


def _allocate_backup_path(backup_dir: Path, now_utc: datetime) -> Path:
    stamp = now_utc.strftime("%Y%m%dT%H%M%S_%fZ")
    candidate = backup_dir / f"{BACKUP_PREFIX}{stamp}{BACKUP_SUFFIX}"
    counter = 1
    while candidate.exists():
        candidate = backup_dir / f"{BACKUP_PREFIX}{stamp}_{counter:02d}{BACKUP_SUFFIX}"
        counter += 1
    return candidate


def _prune_old_backups(backup_dir: Path, *, keep_last: int) -> list[Path]:
    existing = sorted(
        (
            p
            for p in backup_dir.iterdir()
            if p.is_file() and p.name.startswith(BACKUP_PREFIX) and p.name.endswith(BACKUP_SUFFIX)
        ),
        key=lambda p: p.name,
        reverse=True,
    )
    pruned: list[Path] = []
    for stale in existing[keep_last:]:
        stale.unlink(missing_ok=True)
        pruned.append(stale)
    return pruned


def backup_sqlite_db(
    db_path: Path,
    backup_dir: Path,
    *,
    keep_last: int = 14,
    pages_per_step: int = 256,
) -> BackupResult:
    """Create a WAL-safe online backup via sqlite3.Connection.backup() and verify integrity."""
    if keep_last < 1:
        msg = f"keep_last must be >= 1, got {keep_last}"
        raise ValueError(msg)
    if not db_path.is_file():
        msg = f"SQLite database not found: {db_path}"
        raise FileNotFoundError(msg)

    backup_dir.mkdir(parents=True, exist_ok=True)
    now_utc = datetime.now(UTC)
    created_at_utc = now_utc.isoformat().replace("+00:00", "Z")
    final_path = _allocate_backup_path(backup_dir, now_utc)

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{BACKUP_PREFIX}",
        suffix=".sqlite.tmp",
        dir=backup_dir,
    )
    os.close(fd)
    tmp_path = Path(tmp_name)

    src_conn: sqlite3.Connection | None = None
    dst_conn: sqlite3.Connection | None = None
    try:
        src_conn = connect_db(db_path)
        dst_conn = sqlite3.connect(str(tmp_path), timeout=30.0)
        src_conn.backup(dst_conn, pages=pages_per_step)
        src_conn.close()
        src_conn = None

        integrity_ok = _check_connection_integrity(dst_conn)
        dst_conn.close()
        dst_conn = None

        if not integrity_ok:
            msg = f"SQLite backup failed PRAGMA integrity_check for {db_path}"
            raise BackupIntegrityError(msg)

        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, final_path)
    except BaseException:
        if src_conn is not None:
            src_conn.close()
        if dst_conn is not None:
            dst_conn.close()
        tmp_path.unlink(missing_ok=True)
        raise

    pruned = _prune_old_backups(backup_dir, keep_last=keep_last)
    return BackupResult(
        source_db=db_path,
        backup_path=final_path,
        size_bytes=final_path.stat().st_size,
        integrity_ok=True,
        pruned_files=pruned,
        created_at_utc=created_at_utc,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.shared.backup",
        description="Safe online SQLite WAL backup with PRAGMA integrity_check and rotation.",
    )
    parser.add_argument("--env-file", type=Path, default=None, help="Optional .env file path.")
    parser.add_argument("--db-path", type=Path, default=None, help="Source SQLite DB path.")
    parser.add_argument(
        "--backup-dir",
        type=Path,
        default=None,
        help="Destination directory (defaults to <JOBHUNTER_DATA_DIR>/backups).",
    )
    parser.add_argument(
        "--keep-last",
        type=int,
        default=14,
        help="Number of recent backups to retain (default: 14).",
    )
    args = parser.parse_args(argv)

    env = EnvSettings(_env_file=args.env_file) if args.env_file is not None else EnvSettings()
    db_path = args.db_path or env.jobhunter_db_path
    backup_dir = args.backup_dir or (env.jobhunter_data_dir / "backups")

    try:
        result = backup_sqlite_db(db_path, backup_dir, keep_last=args.keep_last)
    except (FileNotFoundError, ValueError, BackupIntegrityError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
