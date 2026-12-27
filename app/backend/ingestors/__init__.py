"""Pluggable ingestor exports and default registry."""

from app.backend.ingestors.apify_ingestor import ApifyIngestor
from app.backend.ingestors.base import (
    BaseIngestor,
    IngestorRegistry,
    canonicalize_url,
    compute_dedup_hash,
    normalize_work_mode,
)
from app.backend.ingestors.imap_eml import ImapEmlIngestor, parse_eml_message
from app.backend.ingestors.jobspy_ingestor import JobSpyIngestor
from app.backend.ingestors.json_api import JsonApiIngestor


def default_registry() -> IngestorRegistry:
    """Return an IngestorRegistry preloaded with the closed toolset connectors."""
    registry = IngestorRegistry()
    registry.register("json_api", JsonApiIngestor)
    registry.register("jobspy", JobSpyIngestor)
    registry.register("apify", ApifyIngestor)
    registry.register("imap_eml", ImapEmlIngestor)
    return registry


__all__ = [
    "ApifyIngestor",
    "BaseIngestor",
    "ImapEmlIngestor",
    "IngestorRegistry",
    "JobSpyIngestor",
    "JsonApiIngestor",
    "canonicalize_url",
    "compute_dedup_hash",
    "default_registry",
    "normalize_work_mode",
    "parse_eml_message",
]
