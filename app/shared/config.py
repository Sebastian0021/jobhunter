"""Environment, YAML configuration, and dynamic multi-profile loaders."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.shared.contracts import AppYamlConfig, MasterFacts, TrackProfile


class PiiSettings(BaseSettings):
    """Candidate PII loaded solely for RenderCV CLI injection (never sent to LLMs)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    candidate_full_name: str = ""
    candidate_email: str = ""
    candidate_phone: str = ""
    candidate_location: str = ""
    candidate_website: str = ""
    candidate_linkedin_url: str = ""

    def to_rendercv_cli_args(self) -> list[str]:
        """Return safe argv pairs for RenderCV CLI overrides (omitting blank values)."""
        mapping = (
            ("--cv.name", self.candidate_full_name),
            ("--cv.email", self.candidate_email),
            ("--cv.phone", self.candidate_phone),
            ("--cv.location", self.candidate_location),
            ("--cv.website", self.candidate_website),
        )
        args: list[str] = []
        for flag, raw_value in mapping:
            cleaned = raw_value.strip()
            if cleaned:
                args.extend([flag, cleaned])
        return args


class EnvSettings(BaseSettings):
    """Non-PII runtime environment settings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    jobhunter_data_dir: Path = Path("./data")
    jobhunter_config_path: Path = Path("./data/config.yaml")
    jobhunter_db_path: Path = Path("./data/jobs.sqlite")
    jobhunter_log_level: str = "INFO"

    llm_provider: Literal["hermes", "mock"] = "hermes"
    hermes_bin: str = "hermes"
    opencode_go_api_key: str = ""

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _coerce_legacy_provider(cls, value: Any) -> Any:
        if isinstance(value, str) and value.strip().lower() == "opencode":
            return "hermes"
        return value

    apify_api_token: str = ""
    imap_host: str = ""
    imap_port: int = 993
    imap_user: str = ""
    imap_password: str = ""
    imap_folder: str = "INBOX"

    telegram_bot_token: str = ""
    telegram_owner_user_id: str = ""
    healthchecks_ping_url: str = ""


@dataclass(frozen=True)
class RuntimeBundle:
    """Loaded runtime state without candidate PII."""

    env: EnvSettings
    config: AppYamlConfig
    master_facts: MasterFacts
    tracks: dict[str, TrackProfile]


def _load_yaml_mapping(path: Path) -> dict[str, Any]:
    if not path.is_file():
        msg = f"YAML configuration file not found: {path}"
        raise FileNotFoundError(msg)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        msg = f"Expected a YAML mapping at root of {path}, got {type(raw).__name__}"
        raise ValueError(msg)
    return raw


def load_app_config(config_path: Path) -> AppYamlConfig:
    """Load and validate operational YAML configuration."""
    return AppYamlConfig.model_validate(_load_yaml_mapping(config_path))


def load_master_facts(path: Path) -> MasterFacts:
    """Load and validate immutable candidate evidence bank (zero PII)."""
    return MasterFacts.model_validate(_load_yaml_mapping(path))


def load_tracks(tracks_dir: Path, *, enabled_only: bool = False) -> dict[str, TrackProfile]:
    """Dynamically load 0..N user-defined track profiles from YAML files."""
    if not tracks_dir.exists():
        return {}
    if not tracks_dir.is_dir():
        msg = f"Tracks path is not a directory: {tracks_dir}"
        raise ValueError(msg)

    yaml_files = sorted(
        p
        for p in tracks_dir.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in {".yaml", ".yml"}
    )

    tracks: dict[str, TrackProfile] = {}
    for yaml_path in yaml_files:
        profile = TrackProfile.model_validate(_load_yaml_mapping(yaml_path))
        if yaml_path.stem != profile.track_id:
            msg = (
                f"Track filename mismatch in {yaml_path.name}: "
                f"stem '{yaml_path.stem}' != track_id '{profile.track_id}'"
            )
            raise ValueError(msg)
        if profile.track_id in tracks:
            msg = f"Duplicate track_id '{profile.track_id}' detected in {yaml_path.name}"
            raise ValueError(msg)
        if enabled_only and not profile.enabled:
            continue
        tracks[profile.track_id] = profile
    return tracks


_DEFAULT_DATA_DIR = Path("./data")
_DEFAULT_TRACKS_DIR = "./data/profiles/tracks"
_DEFAULT_MASTER_FACTS_PATH = "./data/profiles/master_facts.yaml"


def _resolve_default_data_path(
    configured_path: str,
    default_literal: str,
    env_data_dir: Path,
    relative_tail: Path,
) -> Path:
    if configured_path == default_literal and env_data_dir != _DEFAULT_DATA_DIR:
        return env_data_dir / relative_tail
    return Path(configured_path)


def load_runtime_bundle(env: EnvSettings | None = None) -> RuntimeBundle:
    """Load non-PII runtime bundle, tolerating blank first-run data directories."""
    resolved_env = env if env is not None else EnvSettings()
    config = (
        load_app_config(resolved_env.jobhunter_config_path)
        if resolved_env.jobhunter_config_path.is_file()
        else AppYamlConfig()
    )
    facts_path = _resolve_default_data_path(
        config.app.master_facts_path,
        _DEFAULT_MASTER_FACTS_PATH,
        resolved_env.jobhunter_data_dir,
        Path("profiles/master_facts.yaml"),
    )
    tracks_dir = _resolve_default_data_path(
        config.app.tracks_dir,
        _DEFAULT_TRACKS_DIR,
        resolved_env.jobhunter_data_dir,
        Path("profiles/tracks"),
    )
    master_facts = load_master_facts(facts_path) if facts_path.is_file() else MasterFacts()
    tracks = load_tracks(tracks_dir)
    return RuntimeBundle(
        env=resolved_env,
        config=config,
        master_facts=master_facts,
        tracks=tracks,
    )
