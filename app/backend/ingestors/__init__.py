"""Pluggable ingestor exports and default registry."""

from app.backend.ingestors.aeok_ingestor import AeokIngestor
from app.backend.ingestors.apify_ingestor import ApifyIngestor
from app.backend.ingestors.base import (
    BaseIngestor,
    IngestorRegistry,
    canonicalize_url,
    compute_dedup_hash,
    normalize_work_mode,
)
from app.backend.ingestors.computrabajo_ingestor import ComputrabajoIngestor
from app.backend.ingestors.imap_eml import ImapEmlIngestor, parse_eml_message
from app.backend.ingestors.indeed_ingestor import IndeedCffiIngestor
from app.backend.ingestors.jobspy_ingestor import JobSpyIngestor
from app.backend.ingestors.json_api import JsonApiIngestor
from app.backend.ingestors.linkedin_ingestor import LinkedInGuestIngestor


def default_registry() -> IngestorRegistry:
    """Return an IngestorRegistry preloaded with the closed toolset connectors."""
    registry = IngestorRegistry()
    registry.register("json_api", JsonApiIngestor)
    registry.register("jobspy", JobSpyIngestor)
    registry.register("apify", ApifyIngestor)
    registry.register("imap_eml", ImapEmlIngestor)
    registry.register("computrabajo", ComputrabajoIngestor)
    registry.register("indeed_cffi", IndeedCffiIngestor)
    registry.register("linkedin_guest", LinkedInGuestIngestor)
    registry.register("aeok", AeokIngestor)
    return registry


__all__ = [
    "AeokIngestor",
    "ApifyIngestor",
    "BaseIngestor",
    "ComputrabajoIngestor",
    "ImapEmlIngestor",
    "IndeedCffiIngestor",
    "IngestorRegistry",
    "JobSpyIngestor",
    "JsonApiIngestor",
    "LinkedInGuestIngestor",
    "canonicalize_url",
    "compute_dedup_hash",
    "default_registry",
    "normalize_work_mode",
    "parse_eml_message",
]
