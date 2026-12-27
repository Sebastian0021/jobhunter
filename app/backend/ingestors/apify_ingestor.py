"""Generic Apify Actor glue connector (actor_id and input_payload 100% from config)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.backend.ingestors.base import BaseIngestor, compute_dedup_hash, normalize_work_mode
from app.shared.config import EnvSettings
from app.shared.contracts import IngestorConfig, JobOffer


def _default_apify_client(token: str) -> Any:
    from apify_client import ApifyClient

    return ApifyClient(token)


def _pick(item: dict[str, Any], keys: list[str]) -> str:
    for key in keys:
        val = item.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


class ApifyIngestor(BaseIngestor):
    """Runs any configured Apify job actor and normalizes dataset items to JobOffer."""

    def __init__(
        self,
        config: IngestorConfig,
        env: EnvSettings,
        *,
        client_factory: Callable[[str], Any] | None = None,
    ) -> None:
        super().__init__(config=config, env=env)
        self._client_factory = client_factory or _default_apify_client

    def fetch(self) -> list[JobOffer]:
        actor_id = str(self.config.params.get("actor_id", "")).strip()
        if not actor_id:
            return []
        token = self.env.apify_api_token.strip()
        if not token:
            msg = f"APIFY_API_TOKEN is required for Apify ingestor '{self.ingestor_id}'"
            raise ValueError(msg)

        run_input = dict(self.config.params.get("input_payload") or {})
        client = self._client_factory(token)
        run = client.actor(actor_id).call(run_input=run_input)
        dataset_id = run.get("defaultDatasetId") if isinstance(run, dict) else None
        if not dataset_id:
            return []

        offers: list[JobOffer] = []
        for item in client.dataset(dataset_id).iterate_items():
            if not isinstance(item, dict):
                continue
            title = _pick(item, ["title", "positionName", "jobTitle", "name"])
            url = _pick(item, ["url", "jobUrl", "link", "applyUrl"])
            if not title or not url:
                continue
            company = _pick(item, ["company", "companyName", "employer"]) or "Unknown"
            external_id = _pick(item, ["id", "jobId", "externalId"]) or url
            description = _pick(item, ["description", "descriptionText", "summary"]) or title
            location = _pick(item, ["location", "city", "place"]) or None
            work_mode = normalize_work_mode(_pick(item, ["workMode", "modality", "remote"]))

            offers.append(
                JobOffer(
                    source_id=self.ingestor_id,
                    external_id=external_id,
                    dedup_hash=compute_dedup_hash(self.ingestor_id, title, company, url),
                    title=title,
                    company=company,
                    url=url,
                    location=location,
                    work_mode=work_mode,
                    description_raw=description,
                    raw_payload=item,
                )
            )
        return offers
