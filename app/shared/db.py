"""SQLite WAL connection factory, BEGIN IMMEDIATE transactions, and migrations."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def _utc_iso_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _split_sql_statements(sql: str) -> list[str]:
    """Split a migration SQL script into complete statements without implicit COMMIT."""
    statements: list[str] = []
    buffer: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if not buffer and (not stripped or stripped.startswith("--")):
            continue
        buffer.append(line)
        candidate = "\n".join(buffer)
        if sqlite3.complete_statement(candidate):
            cleaned = candidate.strip()
            if cleaned:
                statements.append(cleaned)
            buffer.clear()
    leftover = "\n".join(buffer).strip()
    if leftover:
        statements.append(leftover)
    return statements


def connect_db(db_path: Path) -> sqlite3.Connection:
    """Open a SQLite connection configured for WAL concurrency and strict FKs."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(db_path),
        timeout=30.0,
        isolation_level=None,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def write_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Execute write operations inside an explicit BEGIN IMMEDIATE transaction."""
    conn.execute("BEGIN IMMEDIATE;")
    try:
        yield conn
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    else:
        conn.execute("COMMIT;")


def apply_migrations(
    conn: sqlite3.Connection,
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
) -> list[str]:
    """Apply pending SQL migration files idempotently under BEGIN IMMEDIATE."""
    with write_transaction(conn):
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
            """
        )

    applied = {
        row["version"] for row in conn.execute("SELECT version FROM schema_migrations;").fetchall()
    }

    migration_files = sorted(
        p for p in migrations_dir.iterdir() if p.is_file() and p.suffix.lower() == ".sql"
    )

    newly_applied: list[str] = []
    for sql_file in migration_files:
        version = sql_file.name
        if version in applied:
            continue
        statements = _split_sql_statements(sql_file.read_text(encoding="utf-8"))
        # PRAGMA foreign_keys is a no-op inside transactions in SQLite; disable it outside
        # while rebuilding tables and verify PRAGMA foreign_key_check before committing.
        conn.execute("PRAGMA foreign_keys=OFF;")
        try:
            with write_transaction(conn):
                for statement in statements:
                    conn.execute(statement)
                fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()
                if fk_violations:
                    msg = (
                        f"Foreign key check failed after applying {version}: "
                        f"{len(fk_violations)} violation(s)"
                    )
                    raise sqlite3.IntegrityError(msg)
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);",
                    (version, _utc_iso_now()),
                )
        finally:
            conn.execute("PRAGMA foreign_keys=ON;")
        newly_applied.append(version)

    return newly_applied


def init_db(
    db_path: Path,
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
) -> sqlite3.Connection:
    """Connect to SQLite with required PRAGMAs and apply all pending migrations."""
    conn = connect_db(db_path)
    try:
        apply_migrations(conn, migrations_dir=migrations_dir)
    except BaseException:
        conn.close()
        raise
    return conn
