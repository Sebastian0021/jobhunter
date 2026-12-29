"""Environment, YAML configuration, and dynamic multi-user / multi-profile loaders."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import dotenv_values
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.shared.contracts import (
    TRACK_SLUG_RE,
    AppYamlConfig,
    MasterFacts,
    SocialNetworkEntry,
    TrackProfile,
    UserContactProfile,
    UserProfile,
)

DEFAULT_USER_ID = "default"
USER_PII_ENV_KEY_RE = re.compile(r"^USER_[A-Z0-9_]+_CANDIDATE_")
_USER_ID_RE = re.compile(TRACK_SLUG_RE)
_USER_ENV_NORMALIZE_RE = re.compile(r"[^A-Z0-9]+")
_PII_FIELD_ENV_SUFFIXES: tuple[tuple[str, str], ...] = (
    ("candidate_full_name", "FULL_NAME"),
    ("candidate_email", "EMAIL"),
    ("candidate_phone", "PHONE"),
    ("candidate_location", "LOCATION"),
    ("candidate_website", "WEBSITE"),
    ("candidate_linkedin_url", "LINKEDIN_URL"),
)


def _default_user_profile() -> UserProfile:
    return UserProfile(user_id=DEFAULT_USER_ID, display_name="Default")


def _normalize_user_env_prefix(user_id: str) -> str:
    cleaned = _USER_ENV_NORMALIZE_RE.sub("_", user_id.strip().upper()).strip("_")
    return f"USER_{cleaned}_CANDIDATE_" if cleaned else "CANDIDATE_"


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
    social_networks: list[tuple[str, str]] = Field(default_factory=list)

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
class UserRuntimeBundle:
    """Loaded per-user non-PII YAML data under data/users/<user_id>/."""

    user: UserProfile
    master_facts: MasterFacts
    tracks: dict[str, TrackProfile]
    user_dir: Path


@dataclass(frozen=True)
class RuntimeBundle:
    """Loaded runtime state without candidate PII."""

    env: EnvSettings
    config: AppYamlConfig
    master_facts: MasterFacts
    tracks: dict[str, TrackProfile]
    user: UserProfile = field(default_factory=_default_user_profile)
    user_dir: Path | None = None

    @property
    def resolved_tracks_dir(self) -> Path:
        if self.user_dir is not None:
            return self.user_dir / "tracks"
        return _resolve_default_data_path(
            self.config.app.tracks_dir,
            _DEFAULT_TRACKS_DIR,
            self.env.jobhunter_data_dir,
            Path("profiles/tracks"),
        )

    @property
    def resolved_master_facts_path(self) -> Path:
        if self.user_dir is not None:
            return self.user_dir / "master_facts.yaml"
        return _resolve_default_data_path(
            self.config.app.master_facts_path,
            _DEFAULT_MASTER_FACTS_PATH,
            self.env.jobhunter_data_dir,
            Path("profiles/master_facts.yaml"),
        )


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


def load_user_profile(path: Path) -> UserProfile:
    """Load and validate a user.yaml profile ensuring directory/user_id consistency."""
    profile = UserProfile.model_validate(_load_yaml_mapping(path))
    if path.parent.name != profile.user_id:
        msg = (
            f"User directory mismatch for {path}: "
            f"dir '{path.parent.name}' != user_id '{profile.user_id}'"
        )
        raise ValueError(msg)
    return profile


def _find_user_yaml(user_dir: Path) -> Path | None:
    for filename in ("user.yaml", "user.yml"):
        candidate = user_dir / filename
        if candidate.is_file():
            return candidate
    return None


def list_user_profiles(env: EnvSettings | None = None) -> list[UserProfile]:
    """Discover 0..N dynamic users under data/users/<user_id>/user.yaml."""
    resolved_env = env if env is not None else EnvSettings()
    users_dir = resolved_env.jobhunter_data_dir / "users"
    if not users_dir.exists():
        return []
    if not users_dir.is_dir():
        msg = f"Users path is not a directory: {users_dir}"
        raise ValueError(msg)

    profiles: list[UserProfile] = []
    seen: set[str] = set()
    for subdir in sorted(
        p for p in users_dir.iterdir() if p.is_dir() and not p.name.startswith(".")
    ):
        yaml_path = _find_user_yaml(subdir)
        if yaml_path is None:
            continue
        profile = load_user_profile(yaml_path)
        if profile.user_id in seen:
            msg = f"Duplicate user_id '{profile.user_id}' detected under {users_dir}"
            raise ValueError(msg)
        seen.add(profile.user_id)
        profiles.append(profile)
    return profiles


def load_user_runtime_bundle(user_dir: Path) -> UserRuntimeBundle:
    """Load UserProfile, MasterFacts, and 0..N tracks from data/users/<user_id>/."""
    yaml_path = _find_user_yaml(user_dir)
    if yaml_path is None:
        msg = f"User profile YAML not found in {user_dir}"
        raise FileNotFoundError(msg)
    user = load_user_profile(yaml_path)
    facts_path = user_dir / "master_facts.yaml"
    master_facts = load_master_facts(facts_path) if facts_path.is_file() else MasterFacts()
    tracks = load_tracks(user_dir / "tracks")
    return UserRuntimeBundle(
        user=user,
        master_facts=master_facts,
        tracks=tracks,
        user_dir=user_dir,
    )


def _validate_user_id_slug(user_id: str) -> str:
    if not _USER_ID_RE.match(user_id):
        msg = f"Invalid user_id {user_id!r}: must match {TRACK_SLUG_RE}"
        raise ValueError(msg)
    return user_id


def _contact_yaml_path(env: EnvSettings, user_id: str) -> Path:
    validated = _validate_user_id_slug(user_id)
    return env.jobhunter_data_dir / "users" / validated / "contact.yaml"


def _atomic_write_private_yaml(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = yaml.safe_dump(
        payload,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _load_pii_from_env(user_id: str, env_file: Path | None = None) -> PiiSettings:
    """Load per-user PII from USER_<UPPER_ID>_CANDIDATE_* with fallback to CANDIDATE_*."""
    base = PiiSettings(_env_file=env_file) if env_file is not None else PiiSettings()
    resolved_env_file = env_file if env_file is not None else Path(".env")
    file_values: dict[str, str | None] = (
        dict(dotenv_values(resolved_env_file)) if resolved_env_file.is_file() else {}
    )
    prefix = _normalize_user_env_prefix(user_id)
    resolved: dict[str, Any] = {}
    for attr_name, suffix in _PII_FIELD_ENV_SUFFIXES:
        env_key = f"{prefix}{suffix}"
        env_override = os.environ.get(env_key)
        file_override = file_values.get(env_key)
        if env_override is not None and env_override.strip():
            resolved[attr_name] = env_override
        elif file_override is not None and file_override.strip():
            resolved[attr_name] = file_override
        else:
            resolved[attr_name] = str(getattr(base, attr_name))
    linkedin = str(resolved.get("candidate_linkedin_url", "")).strip()
    resolved["social_networks"] = [("LinkedIn", linkedin)] if linkedin else []
    return PiiSettings(_env_file=None, **resolved)


def _pii_from_contact(contact: UserContactProfile) -> PiiSettings:
    linkedin_url = next(
        (
            entry.url_or_handle
            for entry in contact.social_networks
            if entry.network.strip().lower() == "linkedin"
        ),
        "",
    )
    return PiiSettings(
        _env_file=None,
        candidate_full_name=contact.full_name,
        candidate_email=contact.email,
        candidate_phone=contact.phone,
        candidate_location=contact.location,
        candidate_website=contact.website,
        candidate_linkedin_url=linkedin_url,
        social_networks=[(entry.network, entry.url_or_handle) for entry in contact.social_networks],
    )


def load_user_contact(
    env: EnvSettings,
    user_id: str,
    *,
    env_file: Path | None = None,
) -> UserContactProfile:
    """Load data/users/<user_id>/contact.yaml or build a fallback profile from .env PII."""
    contact_path = _contact_yaml_path(env, user_id)
    if contact_path.is_file():
        return UserContactProfile.model_validate(_load_yaml_mapping(contact_path))
    pii = _load_pii_from_env(user_id, env_file=env_file)
    return UserContactProfile(
        full_name=pii.candidate_full_name,
        email=pii.candidate_email,
        phone=pii.candidate_phone,
        location=pii.candidate_location,
        website=pii.candidate_website,
        social_networks=[
            SocialNetworkEntry(network=network, url_or_handle=value)
            for network, value in pii.social_networks
        ],
    )


def save_user_contact(
    env: EnvSettings,
    user_id: str,
    contact: UserContactProfile,
) -> Path:
    """Atomically persist data/users/<user_id>/contact.yaml with strict 0o600 permissions."""
    contact_path = _contact_yaml_path(env, user_id)
    validated = UserContactProfile.model_validate(contact)
    _atomic_write_private_yaml(contact_path, validated.model_dump(mode="json"))
    return contact_path


def load_pii_for_user(
    user_id: str,
    env_file: Path | None = None,
    *,
    env: EnvSettings | None = None,
) -> PiiSettings:
    """Load per-user PII prioritizing contact.yaml, with fallback to .env variables."""
    resolved_env = env
    if resolved_env is None and env_file is None:
        resolved_env = EnvSettings()
    if resolved_env is not None and _USER_ID_RE.match(user_id):
        contact_path = _contact_yaml_path(resolved_env, user_id)
        if contact_path.is_file():
            contact = UserContactProfile.model_validate(_load_yaml_mapping(contact_path))
            return _pii_from_contact(contact)
    return _load_pii_from_env(user_id, env_file=env_file)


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


def _load_legacy_runtime_bundle(
    resolved_env: EnvSettings,
    config: AppYamlConfig,
) -> RuntimeBundle:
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
        user=_default_user_profile(),
        user_dir=None,
    )


def load_user_bundle(
    env: EnvSettings | None = None,
    *,
    user_id: str | None = None,
) -> RuntimeBundle:
    """Load non-PII runtime bundle for a user under data/users/<id>/ with legacy fallback."""
    resolved_env = env if env is not None else EnvSettings()
    config = (
        load_app_config(resolved_env.jobhunter_config_path)
        if resolved_env.jobhunter_config_path.is_file()
        else AppYamlConfig()
    )
    users_dir = resolved_env.jobhunter_data_dir / "users"

    if user_id is not None:
        candidate_dir = users_dir / user_id
        if _find_user_yaml(candidate_dir) is not None:
            user_bundle = load_user_runtime_bundle(candidate_dir)
            return RuntimeBundle(
                env=resolved_env,
                config=config,
                master_facts=user_bundle.master_facts,
                tracks=user_bundle.tracks,
                user=user_bundle.user,
                user_dir=user_bundle.user_dir,
            )
        if user_id == DEFAULT_USER_ID and not list_user_profiles(resolved_env):
            return _load_legacy_runtime_bundle(resolved_env, config)
        msg = f"Unknown user_id {user_id!r}"
        raise KeyError(msg)

    discovered = list_user_profiles(resolved_env)
    if discovered:
        chosen = next((u for u in discovered if u.user_id == DEFAULT_USER_ID), discovered[0])
        user_bundle = load_user_runtime_bundle(users_dir / chosen.user_id)
        return RuntimeBundle(
            env=resolved_env,
            config=config,
            master_facts=user_bundle.master_facts,
            tracks=user_bundle.tracks,
            user=user_bundle.user,
            user_dir=user_bundle.user_dir,
        )

    return _load_legacy_runtime_bundle(resolved_env, config)


def load_runtime_bundle(
    env: EnvSettings | None = None,
    *,
    user_id: str | None = None,
) -> RuntimeBundle:
    """Load non-PII runtime bundle, tolerating blank first-run data directories."""
    return load_user_bundle(env, user_id=user_id)
