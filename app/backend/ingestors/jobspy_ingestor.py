"""Thin glue connector for python-jobspy (all sites, queries, and country from config)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.backend.ingestors.base import BaseIngestor, compute_dedup_hash, normalize_work_mode
from app.shared.config import EnvSettings
from app.shared.contracts import IngestorConfig, JobOffer


def _default_scrape_jobs(**kwargs: Any) -> Any:
    from jobspy import scrape_jobs

    return scrape_jobs(**kwargs)


def _clean_str(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text.lower() in {"nan", "none", "nat"} else text


def _clean_float(value: Any) -> float | None:
    text = _clean_str(value)
    if not text:
        return None
    try:
        parsed = float(text)
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


class JobSpyIngestor(BaseIngestor):
    """Parametrized python-jobspy wrapper (zero hardcoded sites or countries)."""

    def __init__(
        self,
        config: IngestorConfig,
        env: EnvSettings,
        *,
        scrape_fn: Callable[..., Any] | None = None,
    ) -> None:
        super().__init__(config=config, env=env)
        self._scrape_fn = scrape_fn or _default_scrape_jobs

    def fetch(self) -> list[JobOffer]:
        sites = [str(s).strip() for s in (self.config.params.get("sites") or []) if str(s).strip()]
        search_terms = self.config.params.get("search_terms") or []
        if not search_terms and self.config.params.get("search_term"):
            search_terms = [self.config.params["search_term"]]
        search_terms = [str(t).strip() for t in search_terms if str(t).strip()]

        if not sites or not search_terms:
            return []

        location = _clean_str(self.config.params.get("location"))
        country_indeed = _clean_str(self.config.params.get("country_indeed"))
        results_wanted = int(self.config.params.get("results_wanted", 25))
        hours_old = int(self.config.params.get("hours_old", 72))

        offers: list[JobOffer] = []
        for term in search_terms:
            kwargs: dict[str, Any] = {
                "site_name": sites,
                "search_term": term,
                "results_wanted": results_wanted,
                "hours_old": hours_old,
            }
            if location:
                kwargs["location"] = location
            if country_indeed:
                kwargs["country_indeed"] = country_indeed

            result = self._scrape_fn(**kwargs)
            rows: list[dict[str, Any]] = (
                result.to_dict(orient="records")
                if hasattr(result, "to_dict")
                else list(result or [])
            )

            for row in rows:
                title = _clean_str(row.get("title"))
                url = _clean_str(row.get("job_url") or row.get("job_url_direct"))
                if not title or not url:
                    continue
                company = _clean_str(row.get("company")) or "Unknown"
                external_id = _clean_str(row.get("id")) or url
                description = _clean_str(row.get("description")) or title
                work_mode = normalize_work_mode(row.get("is_remote") or row.get("job_type"))
                offers.append(
                    JobOffer(
                        source_id=self.ingestor_id,
                        external_id=external_id,
                        dedup_hash=compute_dedup_hash(self.ingestor_id, title, company, url),
                        title=title,
                        company=company,
                        url=url,
                        location=_clean_str(row.get("location")) or None,
                        work_mode=work_mode,
                        salary_min=_clean_float(row.get("min_amount")),
                        salary_max=_clean_float(row.get("max_amount")),
                        currency=_clean_str(row.get("currency")) or None,
                        description_raw=description,
                        raw_payload={k: _clean_str(v) for k, v in row.items()},
                    )
                )
        return offers
