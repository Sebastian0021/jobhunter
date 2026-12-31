"""Base ingestor interface, deterministic deduplication, and dynamic registry."""

from __future__ import annotations

import hashlib
import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.shared.config import EnvSettings
from app.shared.contracts import AppYamlConfig, IngestorConfig, JobOffer, TrackProfile, WorkMode

_TRACKING_PARAMS_PREFIX = ("utm_", "fbclid", "gclid", "trk", "refid", "trackingid")
_WHITESPACE_RE = re.compile(r"\s+")


def canonicalize_url(url: str) -> str:
    """Normalize a job URL by stripping tracking query parameters and trailing slashes."""
    stripped = url.strip()
    if not stripped:
        return ""
    parts = urlsplit(stripped)
    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith(_TRACKING_PARAMS_PREFIX)
    ]
    normalized_path = parts.path.rstrip("/") or "/"
    return urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            normalized_path,
            urlencode(sorted(filtered_query)),
            "",
        )
    )


def _norm_text(value: str) -> str:
    return _WHITESPACE_RE.sub(" ", value.strip().lower())


def compute_dedup_hash(source_id: str, title: str, company: str, url: str) -> str:
    """Compute a stable SHA-256 hash to deduplicate offers across runs and sources."""
    canon_url = canonicalize_url(url)
    fingerprint = (
        f"url:{canon_url}|{_norm_text(title)}|{_norm_text(company)}"
        if canon_url
        else f"src:{_norm_text(source_id)}|{_norm_text(title)}|{_norm_text(company)}"
    )
    return hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()


def normalize_work_mode(raw: str | bool | float | None) -> WorkMode | None:
    """Normalize heterogeneous work mode flags or labels into WorkMode."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return WorkMode.REMOTE if raw else None
    if not isinstance(raw, str):
        return None
    text = raw.strip().lower()
    if not text:
        return None
    if any(token in text for token in ("remote", "remoto", "teletrabajo", "anywhere")):
        return WorkMode.REMOTE
    if any(token in text for token in ("hybrid", "hibrido", "híbrido", "semi")):
        return WorkMode.HYBRID
    if any(token in text for token in ("onsite", "on-site", "presencial", "in-person")):
        return WorkMode.ONSITE
    return None


class BaseIngestor(ABC):
    """Abstract interface implemented by all pluggable job ingestors."""

    def __init__(self, config: IngestorConfig, env: EnvSettings) -> None:
        self.config = config
        self.env = env
        self._active_tracks: tuple[TrackProfile, ...] = ()
        self.last_run_warning: str | None = None

    @property
    def ingestor_id(self) -> str:
        return self.config.id

    @property
    def active_tracks(self) -> tuple[TrackProfile, ...]:
        return self._active_tracks

    def set_active_tracks(self, tracks: Sequence[TrackProfile]) -> None:
        """Bind active TrackProfiles so ingestors can derive dynamic search queries."""
        self._active_tracks = tuple(tracks)

    def fetch_detail(self, url: str) -> str | None:
        """Optionally fetch the full job description for a single offer URL."""
        return None

    @abstractmethod
    def fetch(self) -> list[JobOffer]:
        """Fetch raw offers from the configured source and normalize to JobOffer."""


class IngestorRegistry:
    """Dynamic registry mapping ingestor type names to BaseIngestor subclasses."""

    def __init__(self) -> None:
        self._factories: dict[str, type[BaseIngestor]] = {}

    def register(self, ingestor_type: str, cls: type[BaseIngestor]) -> None:
        self._factories[ingestor_type.strip().lower()] = cls

    def known_types(self) -> set[str]:
        return set(self._factories.keys())

    def build(self, config: IngestorConfig, env: EnvSettings) -> BaseIngestor:
        key = config.type.strip().lower()
        cls = self._factories.get(key)
        if cls is None:
            msg = f"Unknown ingestor type '{config.type}' for ingestor '{config.id}'"
            raise ValueError(msg)
        return cls(config=config, env=env)

    def build_enabled(self, app_config: AppYamlConfig, env: EnvSettings) -> list[BaseIngestor]:
        return [self.build(cfg, env) for cfg in app_config.ingestors if cfg.enabled]
