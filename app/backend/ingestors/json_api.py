"""Public JSON API ingestor (supports Get on Board JSON API and generic endpoints)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx

from app.backend.ingestors.base import BaseIngestor, compute_dedup_hash, normalize_work_mode
from app.shared.config import EnvSettings
from app.shared.contracts import IngestorConfig, JobOffer


def _parse_iso_dt(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


class JsonApiIngestor(BaseIngestor):
    """Glue connector consuming public JSON job APIs without HTML scraping."""

    def __init__(
        self,
        config: IngestorConfig,
        env: EnvSettings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(config=config, env=env)
        self._transport = transport

    def _build_urls(self) -> list[str]:
        base_url = str(self.config.params.get("base_url", "")).strip().rstrip("/")
        if not base_url:
            return []
        categories = self.config.params.get("categories") or []
        per_page = int(self.config.params.get("per_page", 50))
        if categories:
            return [
                f"{base_url}/api/v0/categories/{cat}/jobs?per_page={per_page}" for cat in categories
            ]
        endpoint = str(self.config.params.get("endpoint", "")).strip()
        if endpoint:
            return [f"{base_url}/{endpoint.lstrip('/')}"]
        return [base_url]

    def _normalize_item(self, item: dict[str, Any]) -> JobOffer | None:
        attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else item
        links = item.get("links") if isinstance(item.get("links"), dict) else {}

        title = str(attrs.get("title", "")).strip()
        company_raw = attrs.get("company", "")
        if isinstance(company_raw, dict):
            company = str(
                company_raw.get("data", {}).get("attributes", {}).get("name")
                or company_raw.get("name")
                or ""
            ).strip()
        else:
            company = str(company_raw).strip()

        url = str(links.get("public_url") or attrs.get("url") or item.get("url") or "").strip()
        if not title or not url:
            return None
        if not company:
            company = "Unknown"

        external_id = str(item.get("id") or attrs.get("id") or url)
        description = str(
            attrs.get("description")
            or attrs.get("functions")
            or attrs.get("description_raw")
            or title
        )
        location_raw = attrs.get("countries") or attrs.get("location")
        location = (
            ", ".join(str(x) for x in location_raw)
            if isinstance(location_raw, list)
            else (str(location_raw).strip() or None if location_raw is not None else None)
        )
        work_mode = normalize_work_mode(attrs.get("remote") or attrs.get("work_mode"))

        return JobOffer(
            source_id=self.ingestor_id,
            external_id=external_id,
            dedup_hash=compute_dedup_hash(self.ingestor_id, title, company, url),
            title=title,
            company=company,
            url=url,
            location=location,
            work_mode=work_mode,
            salary_min=_to_float(attrs.get("min_salary") or attrs.get("salary_min")),
            salary_max=_to_float(attrs.get("max_salary") or attrs.get("salary_max")),
            currency=(str(attrs.get("currency")).strip() if attrs.get("currency") else None),
            description_raw=description,
            published_at=_parse_iso_dt(attrs.get("published_at")),
            raw_payload=item,
        )

    def fetch(self) -> list[JobOffer]:
        urls = self._build_urls()
        if not urls:
            return []

        timeout = float(self.config.params.get("timeout_seconds", 20.0))
        items_key = str(self.config.params.get("items_key", "data"))
        offers: list[JobOffer] = []

        with httpx.Client(timeout=timeout, transport=self._transport) as client:
            for url in urls:
                response = client.get(url)
                response.raise_for_status()
                payload = response.json()
                raw_items = payload.get(items_key, []) if isinstance(payload, dict) else payload
                if not isinstance(raw_items, list):
                    continue
                for raw_item in raw_items:
                    if isinstance(raw_item, dict):
                        offer = self._normalize_item(raw_item)
                        if offer is not None:
                            offers.append(offer)
        return offers
