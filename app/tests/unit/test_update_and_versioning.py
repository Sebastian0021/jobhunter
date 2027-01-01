"""Unit and offline smoke tests for safe updates, SemVer classification, and staging."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from app.backend.api.main import create_app
from app.shared.config import EnvSettings, save_user_contact
from app.shared.contracts import (
    AppYamlConfig,
    MasterFacts,
    TrackProfile,
    UserContactProfile,
    UserProfile,
)
from app.shared.db import init_db, write_transaction
from app.shared.update_verify import (
    classify_update,
    create_private_snapshot,
    extract_changelog_section,
    get_project_version,
    verify_post_update,
)
from app.shared.update_verify import main as update_verify_main

REPO_ROOT = Path(__file__).resolve().parents[3]
UPDATE_SCRIPT = REPO_ROOT / "scripts" / "update.sh"
STAGING_SCRIPT = REPO_ROOT / "scripts" / "run-staging.sh"
BACKUP_SCRIPT = REPO_ROOT / "scripts" / "backup-db.sh"


def _write_yaml(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _create_private_fixture(root: Path) -> tuple[Path, Path, Path]:
    """Create a realistic isolated private data directory + .env + SQLite DB."""
    root.mkdir(parents=True, exist_ok=True)
    data_dir = root / "data"
    db_path = data_dir / "jobs.sqlite"
    env_path = root / ".env"
    env_path.write_text("JOBHUNTER_LOG_LEVEL=INFO\n", encoding="utf-8")

    _write_yaml(data_dir / "config.yaml", AppYamlConfig().model_dump(mode="json"))

    user_dir = data_dir / "users" / "alice"
    _write_yaml(
        user_dir / "user.yaml",
        UserProfile(user_id="alice", display_name="Alice").model_dump(mode="json"),
    )
    _write_yaml(
        user_dir / "master_facts.yaml",
        MasterFacts().model_dump(mode="json"),
    )
    _write_yaml(
        user_dir / "tracks" / "backend.yaml",
        TrackProfile(track_id="backend", display_name="Backend").model_dump(mode="json"),
    )

    env = EnvSettings(
        _env_file=None,
        jobhunter_data_dir=data_dir,
        jobhunter_config_path=data_dir / "config.yaml",
        jobhunter_db_path=db_path,
    )
    save_user_contact(
        env,
        "alice",
        UserContactProfile(
            full_name="Alice Example",
            email="alice@example.com",
            phone="+54 9 11 5555-0000",
            location="Buenos Aires",
        ),
    )

    conn = init_db(db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                """
                INSERT INTO users (
                    user_id, display_name, cv_enabled, default_max_active_days, updated_at
                )
                VALUES ('alice', 'Alice', 1, 14, '2026-12-31T00:00:00Z');
                """
            )
            conn.execute(
                """
                INSERT INTO tracks (
                    user_id, track_id, display_name, enabled, is_default,
                    config_hash, updated_at
                )
                VALUES ('alice', 'backend', 'Backend', 1, 1, 'hash1', '2026-12-31T00:00:00Z');
                """
            )
            conn.execute(
                """
                INSERT INTO jobs (
                    source_id, external_id, dedup_hash, title, company, url,
                    description_raw, ingested_at
                )
                VALUES (
                    'demo', 'job-1', 'dedup-1', 'Backend Engineer', 'Acme',
                    'https://example.com/jobs/1', 'Python FastAPI role',
                    '2026-12-31T00:00:00Z'
                );
                """
            )
            job_id = conn.execute("SELECT id FROM jobs WHERE dedup_hash = 'dedup-1';").fetchone()[0]
            conn.execute(
                """
                INSERT INTO job_matches (user_id, job_id, track_id, prefilter_passed, lexical_score)
                VALUES ('alice', ?, 'backend', 1, 42.0);
                """,
                (job_id,),
            )
            conn.execute(
                """
                INSERT INTO applications (user_id, job_id, track_id, status, updated_at)
                VALUES ('alice', ?, 'backend', 'applied', '2026-12-31T00:00:00Z');
                """,
                (job_id,),
            )
            conn.execute(
                """
                INSERT INTO permanent_rejects (
                    user_id, dedup_hash, source_id, external_id, rejected_at
                )
                VALUES ('alice', 'dedup-old', 'demo', 'job-old', '2026-12-31T00:00:00Z');
                """
            )
    finally:
        conn.close()

    return data_dir, db_path, env_path


def _clean_git_env() -> dict[str, str]:
    """Return a copy of os.environ stripped of GIT_* vars injected by git hooks/worktrees."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=_clean_git_env(),
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _init_local_git_pair(tmp_path: Path, initial_version: str = "0.9.0") -> tuple[Path, Path, Path]:
    """Create a local bare remote, author repo, and user clone (100% offline)."""
    bare_remote = tmp_path / "remote.git"
    author_repo = tmp_path / "author"
    clone_repo = tmp_path / "clone"

    bare_remote.mkdir()
    _git(bare_remote, "init", "--bare", "--initial-branch=main")

    author_repo.mkdir()
    _git(author_repo, "init", "--initial-branch=main")
    _git(author_repo, "config", "user.email", "test@example.com")
    _git(author_repo, "config", "user.name", "Test User")
    _git(author_repo, "remote", "add", "origin", str(bare_remote))

    (author_repo / "pyproject.toml").write_text(
        f'[project]\nname = "job-hunter"\nversion = "{initial_version}"\n',
        encoding="utf-8",
    )
    (author_repo / "CHANGELOG.md").write_text(
        f"# Changelog\n\n## [{initial_version}] - 2026-12-31\n\n### Added\n- Initial release.\n",
        encoding="utf-8",
    )
    scripts_dir = author_repo / "scripts"
    scripts_dir.mkdir()
    shutil.copy2(UPDATE_SCRIPT, scripts_dir / "update.sh")
    shutil.copy2(BACKUP_SCRIPT, scripts_dir / "backup-db.sh")
    os.chmod(scripts_dir / "update.sh", 0o755)
    os.chmod(scripts_dir / "backup-db.sh", 0o755)

    _git(author_repo, "add", ".")
    _git(author_repo, "commit", "-m", f"chore: release {initial_version}")
    _git(author_repo, "push", "-u", "origin", "main")

    _git(tmp_path, "clone", str(bare_remote), str(clone_repo))
    _git(clone_repo, "config", "user.email", "test@example.com")
    _git(clone_repo, "config", "user.name", "Test User")
    return bare_remote, author_repo, clone_repo


def _push_release_commit(author_repo: Path, version: str, changelog_entry: str) -> str:
    (author_repo / "pyproject.toml").write_text(
        f'[project]\nname = "job-hunter"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    existing = (author_repo / "CHANGELOG.md").read_text(encoding="utf-8")
    updated = existing.replace("# Changelog\n\n", f"# Changelog\n\n{changelog_entry}\n\n", 1)
    (author_repo / "CHANGELOG.md").write_text(updated, encoding="utf-8")
    _git(author_repo, "add", "pyproject.toml", "CHANGELOG.md")
    _git(author_repo, "commit", "-m", f"chore: bump to {version}")
    _git(author_repo, "push", "origin", "main")
    return _git(author_repo, "rev-parse", "HEAD")


# ---------------------------------------------------------------------------
# Version & SemVer classification tests
# ---------------------------------------------------------------------------


def test_get_project_version_reads_pyproject(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "job-hunter"\nversion = "0.9.0"\n', encoding="utf-8")
    assert get_project_version(pyproject) == "0.9.0"
    assert get_project_version()  # default repo pyproject.toml


@pytest.mark.parametrize(
    ("current", "target", "expected"),
    [
        ("0.9.0", "0.9.0", "none"),
        ("v0.9.0", "0.9.0", "none"),
        ("0.9.2", "0.9.1", "none"),
        ("0.10.0", "0.9.9", "none"),
        ("2.0.0", "1.9.9", "none"),
        ("0.9.0", "0.9.1", "patch"),
        ("v0.9.0", "v0.9.3", "patch"),
        ("0.9.0", "0.10.0", "minor"),
        ("v0.9.4", "0.10.0", "minor"),
        ("0.9.1", "1.0.0", "major"),
        ("1.0.0", "2.0.0", "major"),
        ("v1.4.2", "v2.0.0", "major"),
    ],
)
def test_classify_update(current: str, target: str, expected: str) -> None:
    assert classify_update(current, target) == expected


def test_classify_update_rejects_invalid_semver() -> None:
    with pytest.raises(ValueError, match="SemVer"):
        classify_update("not-a-version", "0.9.1")


# ---------------------------------------------------------------------------
# CHANGELOG extractor tests
# ---------------------------------------------------------------------------


def test_extract_changelog_section_exact_and_missing(tmp_path: Path) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(
        "# Changelog\n\n"
        "## [Unreleased]\n\n"
        "### Added\n- Future item.\n\n"
        "## [0.9.0] - 2026-12-31\n\n"
        "### Added\n"
        "- Safe update workflow.\n\n"
        "### Migration Notes\n"
        "- Zero destructive SQLite migrations.\n\n"
        "## [0.8.1] - 2026-12-30\n\n"
        "### Fixed\n"
        "- Previous bugfix.\n\n"
        "[Unreleased]: https://example.com/compare/v0.9.0...HEAD\n"
        "[0.9.0]: https://example.com/releases/tag/v0.9.0\n",
        encoding="utf-8",
    )

    section = extract_changelog_section(changelog, "0.9.0")
    assert "## [0.9.0] - 2026-12-31" in section
    assert "Safe update workflow." in section
    assert "### Migration Notes" in section
    assert "Zero destructive SQLite migrations." in section
    assert "Previous bugfix." not in section
    assert "Future item." not in section
    assert "[0.9.0]: https://example.com" not in section

    # Optional leading 'v' prefix works identically
    assert extract_changelog_section(changelog, "v0.9.0") == section
    # Missing version returns empty string cleanly
    assert extract_changelog_section(changelog, "9.9.9") == ""
    assert extract_changelog_section(tmp_path / "missing.md", "0.9.0") == ""


# ---------------------------------------------------------------------------
# Private snapshot & post-update verification tests
# ---------------------------------------------------------------------------


def test_snapshot_and_verify_post_update_passes_when_intact(tmp_path: Path) -> None:
    data_dir, db_path, env_path = _create_private_fixture(tmp_path)
    snapshot_path = data_dir / "backups" / "snapshot.json"

    snapshot = create_private_snapshot(data_dir, db_path, env_path, snapshot_path)
    assert snapshot_path.is_file()
    assert ".env" in snapshot["files"]
    assert "config.yaml" in snapshot["files"]
    assert "users/alice/contact.yaml" in snapshot["files"]
    assert snapshot["files"]["users/alice/contact.yaml"]["mode"] == "0600"
    assert "users/alice/tracks/backend.yaml" in snapshot["files"]
    assert snapshot["db_counts"]["applications"] == 1
    assert snapshot["db_counts"]["permanent_rejects"] == 1
    assert snapshot["db_counts"]["users"] == 2  # default + alice

    errors = verify_post_update(data_dir, db_path, env_path, snapshot_path)
    assert errors == []


def test_verify_post_update_detects_missing_contact_yaml(tmp_path: Path) -> None:
    data_dir, db_path, env_path = _create_private_fixture(tmp_path)
    snapshot_path = data_dir / "backups" / "snapshot.json"
    create_private_snapshot(data_dir, db_path, env_path, snapshot_path)

    (data_dir / "users" / "alice" / "contact.yaml").unlink()
    errors = verify_post_update(data_dir, db_path, env_path, snapshot_path)
    assert any("contact.yaml" in err for err in errors)


def test_verify_post_update_detects_insecure_contact_permissions(tmp_path: Path) -> None:
    data_dir, db_path, env_path = _create_private_fixture(tmp_path)
    snapshot_path = data_dir / "backups" / "snapshot.json"
    create_private_snapshot(data_dir, db_path, env_path, snapshot_path)

    os.chmod(data_dir / "users" / "alice" / "contact.yaml", 0o644)
    errors = verify_post_update(data_dir, db_path, env_path, snapshot_path)
    assert any("0600" in err and "contact.yaml" in err for err in errors)


def test_verify_post_update_detects_invalid_private_yaml(tmp_path: Path) -> None:
    data_dir, db_path, env_path = _create_private_fixture(tmp_path)
    snapshot_path = data_dir / "backups" / "snapshot.json"
    create_private_snapshot(data_dir, db_path, env_path, snapshot_path)

    track_path = data_dir / "users" / "alice" / "tracks" / "backend.yaml"
    track_path.write_text(
        "track_id: backend\ndisplay_name: Backend\ncolor: invalid_neon_color\n",
        encoding="utf-8",
    )
    errors = verify_post_update(data_dir, db_path, env_path, snapshot_path)
    assert any("backend.yaml" in err or "tracks" in err for err in errors)


def test_verify_post_update_detects_critical_sqlite_count_drop(tmp_path: Path) -> None:
    data_dir, db_path, env_path = _create_private_fixture(tmp_path)
    snapshot_path = data_dir / "backups" / "snapshot.json"
    create_private_snapshot(data_dir, db_path, env_path, snapshot_path)

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("DELETE FROM applications;")
        conn.execute("DELETE FROM permanent_rejects;")
        conn.commit()
    finally:
        conn.close()

    errors = verify_post_update(data_dir, db_path, env_path, snapshot_path)
    assert any("applications" in err for err in errors)
    assert any("permanent_rejects" in err for err in errors)


def test_update_verify_cli_subcommands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data_dir, db_path, env_path = _create_private_fixture(tmp_path)
    snapshot_path = data_dir / "backups" / "cli-snapshot.json"

    assert update_verify_main(["classify", "0.9.0", "0.10.0"]) == 0
    assert capsys.readouterr().out.strip() == "minor"

    assert (
        update_verify_main(
            [
                "snapshot",
                "--data-dir",
                str(data_dir),
                "--db-path",
                str(db_path),
                "--env-path",
                str(env_path),
                "--output",
                str(snapshot_path),
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert (
        update_verify_main(
            [
                "verify",
                "--data-dir",
                str(data_dir),
                "--db-path",
                str(db_path),
                "--env-path",
                str(env_path),
                "--snapshot",
                str(snapshot_path),
            ]
        )
        == 0
    )


# ---------------------------------------------------------------------------
# Shell syntax & offline smoke tests for scripts/update.sh & run-staging.sh
# ---------------------------------------------------------------------------


def test_shell_scripts_syntax_and_executable() -> None:
    for script in (UPDATE_SCRIPT, STAGING_SCRIPT):
        assert script.is_file(), f"Missing script: {script}"
        assert os.access(script, os.X_OK), f"Script is not executable: {script}"

    result = subprocess.run(
        ["bash", "-n", str(UPDATE_SCRIPT), str(STAGING_SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_update_script_check_mode_reports_without_mutating(tmp_path: Path) -> None:
    _, author_repo, clone_repo = _init_local_git_pair(tmp_path, "0.9.0")
    before_head = _git(clone_repo, "rev-parse", "HEAD")

    _push_release_commit(
        author_repo,
        "0.9.1",
        "## [0.9.1] - 2026-12-31\n\n### Fixed\n- Hotfix for CV link rendering.",
    )

    env = _clean_git_env()
    env["JOBHUNTER_PYTHON_BIN"] = sys.executable
    env["PYTHONPATH"] = str(REPO_ROOT)

    result = subprocess.run(
        [str(clone_repo / "scripts" / "update.sh"), "--check", "--branch", "main", "--skip-deps"],
        cwd=clone_repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "PATCH" in result.stdout.upper()
    assert "Hotfix for CV link rendering." in result.stdout
    assert _git(clone_repo, "rev-parse", "HEAD") == before_head


def test_update_script_blocks_major_without_allow_major(tmp_path: Path) -> None:
    _, author_repo, clone_repo = _init_local_git_pair(tmp_path, "0.9.1")
    before_head = _git(clone_repo, "rev-parse", "HEAD")

    _push_release_commit(
        author_repo,
        "1.0.0",
        "## [1.0.0] - 2027-01-15\n\n### Migration Notes\n- Major GA release.",
    )

    env = _clean_git_env()
    env["JOBHUNTER_PYTHON_BIN"] = sys.executable
    env["PYTHONPATH"] = str(REPO_ROOT)

    result = subprocess.run(
        [str(clone_repo / "scripts" / "update.sh"), "--yes", "--branch", "main", "--skip-deps"],
        cwd=clone_repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    combined = (result.stdout + "\n" + result.stderr).lower()
    assert "major" in combined
    assert "--allow-major" in combined
    assert _git(clone_repo, "rev-parse", "HEAD") == before_head


def test_update_script_rolls_back_and_preserves_private_data_on_failure(tmp_path: Path) -> None:
    _, author_repo, clone_repo = _init_local_git_pair(tmp_path, "0.9.0")
    data_dir, db_path, env_path = _create_private_fixture(clone_repo)
    before_head = _git(clone_repo, "rev-parse", "HEAD")

    _push_release_commit(
        author_repo,
        "0.9.1",
        "## [0.9.1] - 2026-12-31\n\n### Fixed\n- Patch with simulated post-update failure.",
    )

    # Simulate a post-update failure that corrupts/deletes DB rows before failing
    failing_cmd = (
        f'"{sys.executable}" -c "import sqlite3; '
        f"c=sqlite3.connect('{db_path}'); "
        "c.execute('DELETE FROM applications;'); c.commit(); c.close()\" && exit 1"
    )

    env = _clean_git_env()
    env["JOBHUNTER_PYTHON_BIN"] = sys.executable
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["JOBHUNTER_DATA_DIR"] = str(data_dir)
    env["JOBHUNTER_DB_PATH"] = str(db_path)
    env["JOBHUNTER_ENV_FILE"] = str(env_path)
    env["JOBHUNTER_UPDATE_SMOKE_CMD"] = failing_cmd

    result = subprocess.run(
        [str(clone_repo / "scripts" / "update.sh"), "--yes", "--branch", "main", "--skip-deps"],
        cwd=clone_repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "rollback" in (result.stdout + "\n" + result.stderr).lower()
    assert _git(clone_repo, "rev-parse", "HEAD") == before_head

    # Private files & permissions remain intact and DB row was restored from backup
    contact_path = data_dir / "users" / "alice" / "contact.yaml"
    assert contact_path.is_file()
    assert stat.S_IMODE(contact_path.stat().st_mode) == 0o600
    assert (data_dir / "config.yaml").is_file()
    assert env_path.is_file()

    conn = sqlite3.connect(str(db_path))
    try:
        app_count = conn.execute("SELECT COUNT(*) FROM applications;").fetchone()[0]
    finally:
        conn.close()
    assert app_count == 1


def test_update_script_applies_patch_and_creates_backup_and_snapshot(tmp_path: Path) -> None:
    _, author_repo, clone_repo = _init_local_git_pair(tmp_path, "0.9.0")
    data_dir, db_path, env_path = _create_private_fixture(clone_repo)

    target_head = _push_release_commit(
        author_repo,
        "0.9.1",
        "## [0.9.1] - 2026-12-31\n\n### Fixed\n- Clean patch update.",
    )

    env = _clean_git_env()
    env["JOBHUNTER_PYTHON_BIN"] = sys.executable
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["JOBHUNTER_DATA_DIR"] = str(data_dir)
    env["JOBHUNTER_DB_PATH"] = str(db_path)
    env["JOBHUNTER_ENV_FILE"] = str(env_path)
    env["JOBHUNTER_UPDATE_SMOKE_CMD"] = "true"

    result = subprocess.run(
        [str(clone_repo / "scripts" / "update.sh"), "--yes", "--branch", "main", "--skip-deps"],
        cwd=clone_repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert _git(clone_repo, "rev-parse", "HEAD") == target_head
    backups_dir = data_dir / "backups"
    assert list(backups_dir.glob("jobs-*.sqlite"))
    assert list(backups_dir.glob("update-snapshot-*.json"))
    contact_path = data_dir / "users" / "alice" / "contact.yaml"
    assert stat.S_IMODE(contact_path.stat().st_mode) == 0o600


def test_run_staging_script_isolates_data_and_copies_safely(tmp_path: Path) -> None:
    src_data, _, _ = _create_private_fixture(tmp_path / "prod")
    staging_dir = tmp_path / "staging-data"

    env = _clean_git_env()
    env["JOBHUNTER_PYTHON_BIN"] = sys.executable
    env["JOBHUNTER_SOURCE_DATA_DIR"] = str(src_data)

    # Default dry-run must use .staging-data and port 8001, never real data/
    default_run = subprocess.run(
        [str(STAGING_SCRIPT), "--dry-run"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert default_run.returncode == 0, default_run.stderr
    assert ".staging-data" in default_run.stdout
    assert "127.0.0.1:8001" in default_run.stdout

    # --copy-data copies config, users (0600 contact.yaml), and WAL-safe SQLite backup
    copy_run = subprocess.run(
        [
            str(STAGING_SCRIPT),
            "--copy-data",
            "--data-dir",
            str(staging_dir),
            "--port",
            "8011",
            "--dry-run",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert copy_run.returncode == 0, copy_run.stderr
    assert (staging_dir / "config.yaml").is_file()
    copied_contact = staging_dir / "users" / "alice" / "contact.yaml"
    assert copied_contact.is_file()
    assert stat.S_IMODE(copied_contact.stat().st_mode) == 0o600

    copied_db = staging_dir / "jobs.sqlite"
    assert copied_db.is_file()
    conn = sqlite3.connect(str(copied_db))
    try:
        integrity = conn.execute("PRAGMA integrity_check;").fetchone()[0]
        app_count = conn.execute("SELECT COUNT(*) FROM applications;").fetchone()[0]
    finally:
        conn.close()
    assert str(integrity).lower() == "ok"
    assert app_count == 1

    # Refuses targeting the real production data/ directory
    refused = subprocess.run(
        [str(STAGING_SCRIPT), "--data-dir", str(REPO_ROOT / "data"), "--dry-run"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert refused.returncode != 0


# ---------------------------------------------------------------------------
# Release SemVer, /health.version, and CHANGELOG.md consistency tests
# ---------------------------------------------------------------------------


def test_pyproject_version_is_semver_0_10_0() -> None:
    version = get_project_version(REPO_ROOT / "pyproject.toml")
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), f"Expected clean SemVer, got {version!r}"
    assert version == "0.10.0"


def test_health_endpoint_exposes_project_version(tmp_path: Path) -> None:
    data_dir, db_path, _ = _create_private_fixture(tmp_path)
    env = EnvSettings(
        _env_file=None,
        jobhunter_data_dir=data_dir,
        jobhunter_config_path=data_dir / "config.yaml",
        jobhunter_db_path=db_path,
    )
    app = create_app(env)
    expected_version = get_project_version()
    assert app.version == expected_version

    client = TestClient(app)
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok", "version": expected_version}


def test_root_changelog_has_non_empty_section_for_current_version() -> None:
    changelog_path = REPO_ROOT / "CHANGELOG.md"
    assert changelog_path.is_file(), "CHANGELOG.md must exist at repository root"
    current_version = get_project_version(REPO_ROOT / "pyproject.toml")
    assert current_version == "0.10.0"

    section = extract_changelog_section(changelog_path, current_version)
    assert section, f"CHANGELOG.md is missing section for {current_version}"
    assert "### Agregado" in section
    assert "### Cambiado" in section
    assert "### Corregido" in section
    assert "### Notas de migración" in section
    assert "### Added" not in section
    assert "### Migration Notes" not in section

    # 0.9.1 was never published and must be cleanly consolidated into 0.10.0
    assert extract_changelog_section(changelog_path, "0.9.1") == ""
    assert "## [0.9.1]" not in changelog_path.read_text(encoding="utf-8")

    unreleased = extract_changelog_section(changelog_path, "unreleased")
    assert "## [Sin publicar]" in unreleased


def test_extract_changelog_section_supports_sin_publicar(tmp_path: Path) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(
        "# Registro de cambios\n\n"
        "## [Sin publicar]\n\n"
        "### Agregado\n- Cambio pendiente.\n\n"
        "## [0.9.1] - 2026-12-31\n\n"
        "### Corregido\n- Ajuste menor.\n",
        encoding="utf-8",
    )

    section_en = extract_changelog_section(changelog, "unreleased")
    section_es = extract_changelog_section(changelog, "sin publicar")
    assert "## [Sin publicar]" in section_en
    assert "Cambio pendiente." in section_en
    assert "Ajuste menor." not in section_en
    assert section_es == section_en


# ---------------------------------------------------------------------------
# Auto-restart and /health.version verification tests for scripts/update.sh
# ---------------------------------------------------------------------------


@contextmanager
def _mock_health_server(
    status: int = 200,
    payload: dict[str, Any] | None = None,
) -> Iterator[str]:
    """Start a local ephemeral HTTP server exposing /health and yield its URL."""
    body = json.dumps(payload or {"status": "ok"}).encode("utf-8")

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path != "/health":
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/health"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _setup_patch_update_fixture(
    tmp_path: Path,
    *,
    initial_version: str = "0.9.0",
    target_version: str = "0.9.1",
) -> tuple[Path, str, str, dict[str, str]]:
    _, author_repo, clone_repo = _init_local_git_pair(tmp_path, initial_version)
    data_dir, db_path, env_path = _create_private_fixture(clone_repo)
    before_head = _git(clone_repo, "rev-parse", "HEAD")
    target_head = _push_release_commit(
        author_repo,
        target_version,
        f"## [{target_version}] - 2026-12-31\n\n### Corregido\n- Ajuste de prueba.",
    )
    env = _clean_git_env()
    env["JOBHUNTER_PYTHON_BIN"] = sys.executable
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["JOBHUNTER_DATA_DIR"] = str(data_dir)
    env["JOBHUNTER_DB_PATH"] = str(db_path)
    env["JOBHUNTER_ENV_FILE"] = str(env_path)
    env["JOBHUNTER_UPDATE_SMOKE_CMD"] = "true"
    env["JOBHUNTER_HEALTH_TIMEOUT"] = "3"
    env["JOBHUNTER_HEALTH_INTERVAL"] = "0.1"
    return clone_repo, before_head, target_head, env


def test_update_script_auto_restarts_and_verifies_health_version(tmp_path: Path) -> None:
    clone_repo, _, target_head, env = _setup_patch_update_fixture(tmp_path)
    marker = tmp_path / "restarted.marker"
    env["JOBHUNTER_RESTART_CMD"] = f'printf "restarted" > "{marker}"'

    with _mock_health_server(200, {"status": "ok", "version": "0.9.1"}) as health_url:
        result = subprocess.run(
            [
                str(clone_repo / "scripts" / "update.sh"),
                "--yes",
                "--branch",
                "main",
                "--skip-deps",
                "--health-url",
                health_url,
            ],
            cwd=clone_repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    assert result.returncode == 0, result.stderr
    assert marker.read_text(encoding="utf-8") == "restarted"
    assert _git(clone_repo, "rev-parse", "HEAD") == target_head
    assert "0.9.1" in result.stdout
    assert "reinic" in result.stdout.lower()


def test_update_script_rolls_back_on_mismatched_health_version(tmp_path: Path) -> None:
    clone_repo, before_head, _, env = _setup_patch_update_fixture(tmp_path)
    env["JOBHUNTER_RESTART_CMD"] = "true"

    with _mock_health_server(200, {"status": "ok", "version": "0.9.0"}) as health_url:
        result = subprocess.run(
            [
                str(clone_repo / "scripts" / "update.sh"),
                "--yes",
                "--branch",
                "main",
                "--skip-deps",
                "--health-url",
                health_url,
            ],
            cwd=clone_repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    assert result.returncode != 0
    assert _git(clone_repo, "rev-parse", "HEAD") == before_head
    combined = (result.stdout + "\n" + result.stderr).lower()
    assert "rollback" in combined
    assert "0.9.1" in combined


def test_update_script_rolls_back_on_health_timeout(tmp_path: Path) -> None:
    clone_repo, before_head, _, env = _setup_patch_update_fixture(tmp_path)
    env["JOBHUNTER_RESTART_CMD"] = "true"

    with _mock_health_server(503, {"status": "starting"}) as health_url:
        result = subprocess.run(
            [
                str(clone_repo / "scripts" / "update.sh"),
                "--yes",
                "--branch",
                "main",
                "--skip-deps",
                "--health-url",
                health_url,
            ],
            cwd=clone_repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    assert result.returncode != 0
    assert _git(clone_repo, "rev-parse", "HEAD") == before_head
    assert "rollback" in (result.stdout + "\n" + result.stderr).lower()


def test_update_script_restart_mode_none_skips_restart_and_health(tmp_path: Path) -> None:
    clone_repo, _, target_head, env = _setup_patch_update_fixture(tmp_path)
    marker = tmp_path / "should_not_exist.marker"
    env["JOBHUNTER_RESTART_CMD"] = f'printf "bad" > "{marker}"'

    result = subprocess.run(
        [
            str(clone_repo / "scripts" / "update.sh"),
            "--yes",
            "--branch",
            "main",
            "--skip-deps",
            "--restart-mode",
            "none",
            "--health-url",
            "http://127.0.0.1:1/health",
        ],
        cwd=clone_repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not marker.exists()
    assert _git(clone_repo, "rev-parse", "HEAD") == target_head


def test_update_script_rejects_invalid_restart_mode(tmp_path: Path) -> None:
    _, _, clone_repo = _init_local_git_pair(tmp_path, "0.9.0")
    env = _clean_git_env()
    env["JOBHUNTER_PYTHON_BIN"] = sys.executable
    env["PYTHONPATH"] = str(REPO_ROOT)

    result = subprocess.run(
        [str(clone_repo / "scripts" / "update.sh"), "--restart-mode", "foo"],
        cwd=clone_repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "--restart-mode" in result.stderr
    assert "foo" in result.stderr


def test_update_script_rolls_back_on_restart_cmd_failure(tmp_path: Path) -> None:
    clone_repo, before_head, _, env = _setup_patch_update_fixture(tmp_path)
    env["JOBHUNTER_RESTART_CMD"] = "exit 42"

    result = subprocess.run(
        [
            str(clone_repo / "scripts" / "update.sh"),
            "--yes",
            "--branch",
            "main",
            "--skip-deps",
        ],
        cwd=clone_repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert _git(clone_repo, "rev-parse", "HEAD") == before_head
    assert "rollback" in (result.stdout + "\n" + result.stderr).lower()
