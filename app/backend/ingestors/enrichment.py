"""Lazy job description enrichment outside SQLite transactions."""

from __future__ import annotations

from app.backend.ingestors import BaseIngestor, IngestorRegistry, default_registry
from app.shared.config import RuntimeBundle
from app.shared.contracts import JobOffer
from app.shared.db import init_db, write_transaction

DEFAULT_MIN_DESCRIPTION_CHARS = 250


def _resolve_ingestor_for_source(
    bundle: RuntimeBundle,
    source_id: str,
    registry: IngestorRegistry | None = None,
) -> BaseIngestor | None:
    cfg = next((item for item in bundle.config.ingestors if item.id == source_id), None)
    if cfg is None:
        return None
    active_registry = registry or default_registry()
    try:
        return active_registry.build(cfg, bundle.env)
    except Exception:  # noqa: BLE001
        return None


def enrich_offer_if_needed(
    offer: JobOffer,
    ingestor: BaseIngestor | None,
    *,
    min_chars: int = DEFAULT_MIN_DESCRIPTION_CHARS,
    force: bool = False,
) -> JobOffer:
    """Fetch full job description when current text is short (or forced); fall back on errors."""
    current = (offer.description_raw or "").strip()
    if ingestor is None or (not force and len(current) >= min_chars):
        return offer
    try:
        detail = ingestor.fetch_detail(offer.url)
    except Exception:  # noqa: BLE001
        return offer
    if not detail:
        return offer
    cleaned = detail.strip()
    if len(cleaned) <= len(current):
        return offer
    return offer.model_copy(update={"description_raw": cleaned})


def enrich_job_description_in_db(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    offer: JobOffer,
    registry: IngestorRegistry | None = None,
    min_chars: int = DEFAULT_MIN_DESCRIPTION_CHARS,
    force: bool = False,
) -> JobOffer:
    """Enrich a JD via fetch_detail strictly outside DB tx and persist if improved."""
    current = (offer.description_raw or "").strip()
    if not force and len(current) >= min_chars:
        return offer
    ingestor = _resolve_ingestor_for_source(bundle, offer.source_id, registry=registry)
    enriched = enrich_offer_if_needed(offer, ingestor, min_chars=min_chars, force=force)
    if enriched.description_raw == offer.description_raw:
        return offer

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                "UPDATE jobs SET description_raw = ? WHERE id = ?;",
                (enriched.description_raw, job_id),
            )
    finally:
        conn.close()
    return enriched
