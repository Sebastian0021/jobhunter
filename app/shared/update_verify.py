"""SemVer classification, CHANGELOG extraction, and private data verification for safe updates."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import re
import sqlite3
import stat
import sys
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import ValidationError

from app.shared.config import (
    EnvSettings,
    load_app_config,
    load_master_facts,
    load_tracks,
    load_user_contact,
    load_user_profile,
)
from app.shared.contracts import TrackProfile
from app.shared.db import init_db

UpdateKind = Literal["none", "patch", "minor", "major"]

TRACKED_DB_TABLES: tuple[str, ...] = (
    "users",
    "tracks",
    "jobs",
    "job_matches",
    "applications",
    "permanent_rejects",
)
CRITICAL_DB_TABLES: tuple[str, ...] = (
    "applications",
    "permanent_rejects",
    "users",
)

_SEMVER_RE = re.compile(r"^[vV]?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")
_CHANGELOG_HEADING_RE = re.compile(r"^##\s+\[?([^\]]+?)\]?(?:\s+-\s+.*|\s*)$")
_MARKDOWN_LINK_REF_RE = re.compile(r"^\[[^\]]+\]:\s+\S+")


def get_project_version(pyproject_path: Path | None = None) -> str:
    """Read [project].version from pyproject.toml, falling back to importlib.metadata."""
    default_pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    target = pyproject_path if pyproject_path is not None else default_pyproject

    if target.is_file():
        parsed = tomllib.loads(target.read_text(encoding="utf-8"))
        version = parsed.get("project", {}).get("version")
        if isinstance(version, str) and version.strip():
            return version.strip()
        msg = f"Missing [project].version in {target}"
        raise ValueError(msg)

    if pyproject_path is not None:
        msg = f"pyproject.toml not found: {pyproject_path}"
        raise FileNotFoundError(msg)

    return importlib.metadata.version("job-hunter")


def _parse_semver(raw: str) -> tuple[int, int, int, str | None]:
    match = _SEMVER_RE.match(raw.strip())
    if match is None:
        msg = f"Invalid SemVer version string: {raw!r}"
        raise ValueError(msg)
    return int(match.group(1)), int(match.group(2)), int(match.group(3)), match.group(4)


def classify_update(current_version: str, target_version: str) -> UpdateKind:
    """Classify a SemVer transition as none, patch, minor, or major."""
    cur_major, cur_minor, cur_patch, cur_pre = _parse_semver(current_version)
    tgt_major, tgt_minor, tgt_patch, tgt_pre = _parse_semver(target_version)

    if tgt_major != cur_major:
        return "major" if tgt_major > cur_major else "none"
    if tgt_minor != cur_minor:
        return "minor" if tgt_minor > cur_minor else "none"
    if tgt_patch != cur_patch:
        return "patch" if tgt_patch > cur_patch else "none"
    if cur_pre is not None and tgt_pre is None:
        return "patch"
    return "none"


def _normalize_changelog_tag(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.lower() in {"unreleased", "sin publicar"}:
        return "unreleased"
    return cleaned.lstrip("vV").lower()


def extract_changelog_section(changelog_path: Path, version: str) -> str:
    """Extract the exact Keep a Changelog section for a version (empty string if missing)."""
    if not changelog_path.is_file():
        return ""

    target = _normalize_changelog_tag(version)
    lines = changelog_path.read_text(encoding="utf-8").splitlines()

    collected: list[str] = []
    capturing = False
    for line in lines:
        if line.startswith("## "):
            if capturing:
                break
            match = _CHANGELOG_HEADING_RE.match(line)
            if match and _normalize_changelog_tag(match.group(1)) == target:
                capturing = True
                collected.append(line)
            continue

        if capturing:
            if _MARKDOWN_LINK_REF_RE.match(line):
                break
            collected.append(line)

    return "\n".join(collected).strip()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_metadata(path: Path) -> dict[str, Any]:
    st = path.stat()
    return {
        "path": str(path),
        "sha256": _sha256_file(path),
        "mode": f"{stat.S_IMODE(st.st_mode):04o}",
        "size_bytes": st.st_size,
    }


def _iter_private_files(data_dir: Path, env_path: Path | None) -> list[tuple[str, Path]]:
    entries: list[tuple[str, Path]] = []
    if env_path is not None and env_path.is_file():
        entries.append((".env", env_path))

    config_path = data_dir / "config.yaml"
    if config_path.is_file():
        entries.append(("config.yaml", config_path))

    users_dir = data_dir / "users"
    if users_dir.is_dir():
        for user_dir in sorted(
            p for p in users_dir.iterdir() if p.is_dir() and not p.name.startswith(".")
        ):
            rel_user = f"users/{user_dir.name}"
            for name in ("user.yaml", "user.yml", "master_facts.yaml", "contact.yaml"):
                candidate = user_dir / name
                if candidate.is_file():
                    entries.append((f"{rel_user}/{name}", candidate))
            tracks_dir = user_dir / "tracks"
            if tracks_dir.is_dir():
                for track_file in sorted(
                    p
                    for p in tracks_dir.iterdir()
                    if p.is_file()
                    and not p.name.startswith(".")
                    and p.suffix.lower() in {".yaml", ".yml"}
                ):
                    entries.append((f"{rel_user}/tracks/{track_file.name}", track_file))

    legacy_profiles = data_dir / "profiles"
    if legacy_profiles.is_dir():
        legacy_facts = legacy_profiles / "master_facts.yaml"
        if legacy_facts.is_file():
            entries.append(("profiles/master_facts.yaml", legacy_facts))
        legacy_tracks = legacy_profiles / "tracks"
        if legacy_tracks.is_dir():
            for track_file in sorted(
                p
                for p in legacy_tracks.iterdir()
                if p.is_file()
                and not p.name.startswith(".")
                and p.suffix.lower() in {".yaml", ".yml"}
            ):
                entries.append((f"profiles/tracks/{track_file.name}", track_file))

    return entries


def _read_db_counts(conn: sqlite3.Connection) -> dict[str, int]:
    existing_tables = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
    }
    counts: dict[str, int] = {}
    for table in TRACKED_DB_TABLES:
        if table in existing_tables:
            row = conn.execute(f"SELECT COUNT(*) FROM {table};").fetchone()
            counts[table] = int(row[0]) if row is not None else 0
        else:
            counts[table] = 0
    return counts


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def create_private_snapshot(
    data_dir: Path,
    db_path: Path,
    env_path: Path | None,
    output_path: Path,
) -> dict[str, Any]:
    """Capture SHA-256 hashes, octal modes, and SQLite row counts before an update."""
    files_meta = {
        key: _file_metadata(path) for key, path in _iter_private_files(data_dir, env_path)
    }

    db_existed = db_path.is_file()
    db_counts: dict[str, int] = {}
    if db_existed:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30.0)
        try:
            db_counts = _read_db_counts(conn)
        finally:
            conn.close()

    snapshot: dict[str, Any] = {
        "created_at_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "data_dir": str(data_dir),
        "db_path": str(db_path),
        "env_path": str(env_path) if env_path is not None else None,
        "db_existed": db_existed,
        "files": files_meta,
        "db_counts": db_counts,
    }
    _atomic_write_json(output_path, snapshot)
    return snapshot


def _validate_private_yamls(data_dir: Path, db_path: Path) -> list[str]:
    errors: list[str] = []
    config_path = data_dir / "config.yaml"
    if config_path.is_file():
        try:
            load_app_config(config_path)
        except (ValidationError, ValueError, yaml.YAMLError, OSError) as exc:
            errors.append(f"Invalid config.yaml ({config_path}): {exc}")

    env = EnvSettings(
        _env_file=None,
        jobhunter_data_dir=data_dir,
        jobhunter_config_path=config_path,
        jobhunter_db_path=db_path,
    )

    users_dir = data_dir / "users"
    if users_dir.is_dir():
        for user_dir in sorted(
            p for p in users_dir.iterdir() if p.is_dir() and not p.name.startswith(".")
        ):
            user_yaml = next(
                (
                    user_dir / name
                    for name in ("user.yaml", "user.yml")
                    if (user_dir / name).is_file()
                ),
                None,
            )
            if user_yaml is not None:
                try:
                    load_user_profile(user_yaml)
                except (ValidationError, ValueError, yaml.YAMLError, OSError) as exc:
                    errors.append(f"Invalid user YAML ({user_yaml}): {exc}")

            facts_path = user_dir / "master_facts.yaml"
            if facts_path.is_file():
                try:
                    load_master_facts(facts_path)
                except (ValidationError, ValueError, yaml.YAMLError, OSError) as exc:
                    errors.append(f"Invalid master_facts.yaml ({facts_path}): {exc}")

            contact_path = user_dir / "contact.yaml"
            if contact_path.is_file():
                mode = stat.S_IMODE(contact_path.stat().st_mode)
                if mode != 0o600:
                    errors.append(
                        f"Insecure permissions on users/{user_dir.name}/contact.yaml: "
                        f"expected 0600, got {mode:04o}"
                    )
                try:
                    load_user_contact(env, user_dir.name)
                except (ValidationError, ValueError, yaml.YAMLError, OSError) as exc:
                    errors.append(f"Invalid contact.yaml ({contact_path}): {exc}")

            tracks_dir = user_dir / "tracks"
            if tracks_dir.is_dir():
                errors.extend(_validate_tracks_dir(tracks_dir))

    legacy_profiles = data_dir / "profiles"
    if legacy_profiles.is_dir():
        legacy_facts = legacy_profiles / "master_facts.yaml"
        if legacy_facts.is_file():
            try:
                load_master_facts(legacy_facts)
            except (ValidationError, ValueError, yaml.YAMLError, OSError) as exc:
                errors.append(f"Invalid legacy master_facts.yaml ({legacy_facts}): {exc}")
        legacy_tracks = legacy_profiles / "tracks"
        if legacy_tracks.is_dir():
            errors.extend(_validate_tracks_dir(legacy_tracks))

    return errors


def _validate_tracks_dir(tracks_dir: Path) -> list[str]:
    errors: list[str] = []
    per_file_failed = False
    for track_file in sorted(
        p
        for p in tracks_dir.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in {".yaml", ".yml"}
    ):
        try:
            raw = yaml.safe_load(track_file.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                msg = f"Expected YAML mapping, got {type(raw).__name__}"
                raise ValueError(msg)
            TrackProfile.model_validate(raw)
        except (ValidationError, ValueError, yaml.YAMLError, OSError) as exc:
            per_file_failed = True
            errors.append(f"Invalid track YAML ({track_file}): {exc}")

    if not per_file_failed:
        try:
            load_tracks(tracks_dir)
        except (ValidationError, ValueError, yaml.YAMLError, OSError) as exc:
            errors.append(f"Invalid tracks directory ({tracks_dir}): {exc}")
    return errors


def verify_post_update(
    data_dir: Path,
    db_path: Path,
    env_path: Path | None,
    snapshot_path: Path,
) -> list[str]:
    """Verify private files, permissions, Pydantic YAML validity, and SQLite integrity."""
    errors: list[str] = []
    try:
        snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"Unable to load pre-update snapshot ({snapshot_path}): {exc}"]

    recorded_files = snapshot.get("files", {})
    if isinstance(recorded_files, dict):
        for key, meta in recorded_files.items():
            if key == ".env":
                target = env_path if env_path is not None else Path(str(meta.get("path", ".env")))
            else:
                target = data_dir / key
            if not target.is_file():
                errors.append(f"Missing private file after update: {key} ({target})")
                continue
            if key == "contact.yaml" or key.endswith("/contact.yaml"):
                mode = stat.S_IMODE(target.stat().st_mode)
                if mode != 0o600:
                    errors.append(f"Insecure permissions on {key}: expected 0600, got {mode:04o}")

    yaml_errors = _validate_private_yamls(data_dir, db_path)
    for err in yaml_errors:
        if err not in errors:
            errors.append(err)

    db_existed = bool(snapshot.get("db_existed", False))
    if db_existed and not db_path.is_file():
        errors.append(f"SQLite database missing after update: {db_path}")
    elif db_path.is_file():
        conn: sqlite3.Connection | None = None
        try:
            conn = init_db(db_path)
            integrity_rows = conn.execute("PRAGMA integrity_check;").fetchall()
            if len(integrity_rows) != 1 or str(integrity_rows[0][0]).lower() != "ok":
                errors.append(f"SQLite PRAGMA integrity_check failed: {integrity_rows!r}")

            fk_rows = conn.execute("PRAGMA foreign_key_check;").fetchall()
            if fk_rows:
                errors.append(
                    f"SQLite PRAGMA foreign_key_check failed with {len(fk_rows)} violation(s)"
                )

            current_counts = _read_db_counts(conn)
            prev_counts = snapshot.get("db_counts", {})
            if isinstance(prev_counts, dict):
                for table in CRITICAL_DB_TABLES:
                    before = int(prev_counts.get(table, 0))
                    after = int(current_counts.get(table, 0))
                    if after < before:
                        errors.append(
                            f"Critical SQLite table '{table}' row count dropped: "
                            f"{before} -> {after}"
                        )
        except (sqlite3.Error, OSError) as exc:
            errors.append(f"SQLite post-update verification error ({db_path}): {exc}")
        finally:
            if conn is not None:
                conn.close()

    return errors


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.shared.update_verify",
        description="Version classification, changelog extraction, and post-update verification.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_version = sub.add_parser("version", help="Print current project version.")
    p_version.add_argument("--pyproject", type=Path, default=None, help="Path to pyproject.toml.")

    p_classify = sub.add_parser("classify", help="Classify SemVer update kind.")
    p_classify.add_argument("current_version", help="Installed version.")
    p_classify.add_argument("target_version", help="Target version.")

    p_notes = sub.add_parser("notes", help="Extract CHANGELOG.md section for a version.")
    p_notes.add_argument("changelog_path", type=Path, help="Path to CHANGELOG.md.")
    p_notes.add_argument("version", help="Version to extract (e.g. 0.9.0 or v0.9.0).")

    p_snap = sub.add_parser("snapshot", help="Create pre-update snapshot of private data.")
    p_snap.add_argument("--data-dir", type=Path, default=None)
    p_snap.add_argument("--db-path", type=Path, default=None)
    p_snap.add_argument("--env-path", type=Path, default=None)
    p_snap.add_argument("--output", type=Path, required=True)

    p_verify = sub.add_parser("verify", help="Verify private data & SQLite after update.")
    p_verify.add_argument("--data-dir", type=Path, default=None)
    p_verify.add_argument("--db-path", type=Path, default=None)
    p_verify.add_argument("--env-path", type=Path, default=None)
    p_verify.add_argument("--snapshot", type=Path, required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "version":
        try:
            print(get_project_version(args.pyproject))
        except (FileNotFoundError, ValueError, importlib.metadata.PackageNotFoundError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        return 0

    if args.command == "classify":
        try:
            print(classify_update(args.current_version, args.target_version))
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        return 0

    if args.command == "notes":
        notes = extract_changelog_section(args.changelog_path, args.version)
        if notes:
            print(notes)
        return 0

    env = EnvSettings(_env_file=args.env_path) if args.env_path is not None else EnvSettings()
    data_dir = args.data_dir or env.jobhunter_data_dir
    db_path = args.db_path or env.jobhunter_db_path
    env_path = args.env_path

    if args.command == "snapshot":
        snapshot = create_private_snapshot(data_dir, db_path, env_path, args.output)
        print(json.dumps(snapshot, ensure_ascii=False, indent=2))
        return 0

    if args.command == "verify":
        errors = verify_post_update(data_dir, db_path, env_path, args.snapshot)
        if errors:
            for err in errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1
        print(json.dumps({"ok": True, "errors": []}, ensure_ascii=False))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
