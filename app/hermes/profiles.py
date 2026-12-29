"""Validated, PII-safe atomic persistence for YAML profiles, config, and .env keys."""

from __future__ import annotations

import copy
import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from app.backend.cv_engine.qa_cv_gate import EMAIL_PII_RE, PHONE_PII_RE
from app.backend.pipeline import sync_tracks_to_db, sync_user_to_db
from app.shared.config import DEFAULT_USER_ID
from app.shared.contracts import AppYamlConfig, MasterFacts, TrackProfile, UserProfile
from app.shared.db import init_db

ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=")
USER_PII_ENV_KEY_RE = re.compile(
    r"^USER_[A-Z0-9_]+_CANDIDATE_(?:FULL_NAME|EMAIL|PHONE|LOCATION|WEBSITE|LINKEDIN_URL)$"
)

ALLOWED_ENV_KEYS: frozenset[str] = frozenset(
    {
        "JOBHUNTER_DATA_DIR",
        "JOBHUNTER_CONFIG_PATH",
        "JOBHUNTER_DB_PATH",
        "JOBHUNTER_LOG_LEVEL",
        "LLM_PROVIDER",
        "HERMES_BIN",
        "OPENCODE_GO_API_KEY",
        "APIFY_API_TOKEN",
        "IMAP_HOST",
        "IMAP_PORT",
        "IMAP_USER",
        "IMAP_PASSWORD",
        "IMAP_FOLDER",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_OWNER_USER_ID",
        "HEALTHCHECKS_PING_URL",
        "CANDIDATE_FULL_NAME",
        "CANDIDATE_EMAIL",
        "CANDIDATE_PHONE",
        "CANDIDATE_LOCATION",
        "CANDIDATE_WEBSITE",
        "CANDIDATE_LINKEDIN_URL",
    }
)


class PiiViolationError(ValueError):
    """Raised when candidate PII (email/phone) is detected in a non-PII YAML profile."""

    def __init__(self, hits: list[str]) -> None:
        self.hits = list(hits)
        joined = ", ".join(self.hits)
        super().__init__(f"PII detected in non-PII profile payload: {joined}")


def find_pii_hits(payload: Any, prefix: str = "") -> list[str]:
    """Recursively scan a structured payload for email or international phone PII."""
    hits: list[str] = []
    if isinstance(payload, str):
        path = prefix or "<root>"
        if EMAIL_PII_RE.search(payload):
            hits.append(f"{path}:email")
        if PHONE_PII_RE.search(payload):
            hits.append(f"{path}:phone")
        return hits
    if isinstance(payload, dict):
        for key, value in payload.items():
            child = f"{prefix}.{key}" if prefix else str(key)
            hits.extend(find_pii_hits(value, child))
        return hits
    if isinstance(payload, list):
        for idx, item in enumerate(payload):
            child = f"{prefix}[{idx}]"
            hits.extend(find_pii_hits(item, child))
        return hits
    return hits


def atomic_write_text(path: Path, content: str, *, mode: int | None = None) -> None:
    """Write text atomically to path using a same-directory temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        if mode is not None:
            os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _dump_yaml(data: dict[str, Any]) -> str:
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False)


_SECTION_ID_PREFIXES: tuple[tuple[str, str], ...] = (
    ("summary_facts", "SUMMARY"),
    ("experience", "EXP"),
    ("projects", "PROJ"),
    ("education", "EDU"),
    ("skills", "SKILL"),
    ("certifications", "CERT"),
    ("languages", "LANG"),
)


def _collect_existing_evidence_ids(data: dict[str, Any]) -> set[str]:
    used: set[str] = set()
    for section, _ in _SECTION_ID_PREFIXES:
        items = data.get(section)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_id = item.get("evidence_id")
            if isinstance(raw_id, str) and raw_id.strip():
                used.add(raw_id.strip())
            highlights = item.get("highlights")
            if isinstance(highlights, list):
                for hl in highlights:
                    if not isinstance(hl, dict):
                        continue
                    hl_id = hl.get("evidence_id")
                    if isinstance(hl_id, str) and hl_id.strip():
                        used.add(hl_id.strip())
    return used


def _allocate_evidence_id(prefix: str, used: set[str], *, separator: str = "-") -> str:
    idx = 1
    while True:
        candidate = (
            f"{prefix}{separator}{idx}"
            if prefix.startswith("EVIDENCE:")
            else f"EVIDENCE:{prefix}{separator}{idx:02d}"
        )
        if candidate not in used:
            used.add(candidate)
            return candidate
        idx += 1


def assign_missing_evidence_ids(data: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy of a MasterFacts payload with unique auto-assigned evidence_ids."""
    cloned: dict[str, Any] = copy.deepcopy(data)
    used = _collect_existing_evidence_ids(cloned)

    for section, prefix in _SECTION_ID_PREFIXES:
        items = cloned.get(section)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_id = item.get("evidence_id")
            if isinstance(raw_id, str) and raw_id.strip():
                parent_id = raw_id.strip()
                item["evidence_id"] = parent_id
            else:
                parent_id = _allocate_evidence_id(prefix, used)
                item["evidence_id"] = parent_id

            highlights = item.get("highlights")
            if isinstance(highlights, list):
                for hl in highlights:
                    if not isinstance(hl, dict):
                        continue
                    hl_raw = hl.get("evidence_id")
                    if isinstance(hl_raw, str) and hl_raw.strip():
                        hl["evidence_id"] = hl_raw.strip()
                    else:
                        hl["evidence_id"] = _allocate_evidence_id(parent_id, used, separator="-H")
    return cloned


def save_master_facts_yaml(data: dict[str, Any], path: Path) -> MasterFacts:
    """Validate (zero PII + strict MasterFacts) and atomically persist master_facts.yaml."""
    hits = find_pii_hits(data)
    if hits:
        raise PiiViolationError(hits)
    validated = MasterFacts.model_validate(data)
    dumped = validated.model_dump(mode="json")
    atomic_write_text(path, _dump_yaml(dumped))
    return validated


def save_user_profile_yaml(
    data: dict[str, Any],
    users_dir: Path,
    *,
    db_path: Path | None = None,
) -> tuple[UserProfile, Path]:
    """Validate (zero PII + strict UserProfile), scaffold user dir, and optionally sync DB."""
    hits = find_pii_hits(data)
    if hits:
        raise PiiViolationError(hits)
    profile = UserProfile.model_validate(data)
    user_dir = users_dir / profile.user_id
    target_path = user_dir / "user.yaml"
    atomic_write_text(target_path, _dump_yaml(profile.model_dump(mode="json")))
    (user_dir / "tracks").mkdir(parents=True, exist_ok=True)
    facts_path = user_dir / "master_facts.yaml"
    if not facts_path.exists():
        atomic_write_text(facts_path, _dump_yaml(MasterFacts().model_dump(mode="json")))

    if db_path is not None:
        conn = init_db(db_path)
        try:
            sync_user_to_db(conn, profile)
        finally:
            conn.close()

    return profile, target_path


def save_track_profile_yaml(
    data: dict[str, Any],
    tracks_dir: Path,
    *,
    db_path: Path | None = None,
    user_id: str = DEFAULT_USER_ID,
) -> tuple[TrackProfile, Path]:
    """Validate (zero PII + strict TrackProfile), write <track_id>.yaml, and optionally sync DB."""
    hits = find_pii_hits(data)
    if hits:
        raise PiiViolationError(hits)
    profile = TrackProfile.model_validate(data)
    target_path = tracks_dir / f"{profile.track_id}.yaml"
    dumped = profile.model_dump(mode="json")
    atomic_write_text(target_path, _dump_yaml(dumped))

    if db_path is not None:
        conn = init_db(db_path)
        try:
            sync_tracks_to_db(conn, {profile.track_id: profile}, user_id=user_id)
        finally:
            conn.close()

    return profile, target_path


def save_app_config_yaml(data: dict[str, Any], config_path: Path) -> AppYamlConfig:
    """Validate strict AppYamlConfig (incl. Fast model ban) and atomically persist config.yaml."""
    config = AppYamlConfig.model_validate(data)
    dumped = config.model_dump(mode="json")
    atomic_write_text(config_path, _dump_yaml(dumped))
    return config


def _format_env_value(value: str) -> str:
    if any(ch in value for ch in ("\n", "\r", "\x00")):
        msg = "Environment value cannot contain multiline or null characters."
        raise ValueError(msg)
    if value == "":
        return ""
    if any(ch.isspace() or ch in {"#", '"', "'", "$", "`"} for ch in value):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def update_env_vars(env_path: Path, updates: Mapping[str, str]) -> list[str]:
    """Atomically update whitelisted .env keys with 0600 permissions without exposing values."""
    normalized: dict[str, str] = {}
    for raw_key, raw_value in updates.items():
        key = raw_key.strip().upper()
        if key not in ALLOWED_ENV_KEYS and not USER_PII_ENV_KEY_RE.match(key):
            msg = f"Unsupported environment key: {key!r}"
            raise ValueError(msg)
        normalized[key] = _format_env_value(str(raw_value))

    if not normalized:
        return []

    existing_lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    remaining = dict(normalized)
    output_lines: list[str] = []

    for line in existing_lines:
        match = ENV_LINE_RE.match(line)
        if match and match.group(1) in remaining:
            key = match.group(1)
            output_lines.append(f"{key}={remaining.pop(key)}")
        else:
            output_lines.append(line)

    for key, formatted in remaining.items():
        output_lines.append(f"{key}={formatted}")

    final_content = "\n".join(output_lines) + "\n"
    atomic_write_text(env_path, final_content, mode=0o600)
    return list(normalized.keys())
