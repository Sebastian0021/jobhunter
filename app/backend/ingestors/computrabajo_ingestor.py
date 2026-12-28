"""Computrabajo SSR HTML ingestor with LD+JSON JobPosting detail extraction."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from typing import Any

import httpx
from bs4 import BeautifulSoup, Tag

from app.backend.ingestors.base import BaseIngestor, compute_dedup_hash, normalize_work_mode
from app.backend.ingestors.html_common import (
    build_browser_headers,
    clean_offer_url,
    fetch_html_content,
    parse_relative_date,
    resolve_ingestor_queries,
    slugify_search_term,
    strip_html_to_text,
)
from app.shared.config import EnvSettings
from app.shared.contracts import IngestorConfig, JobOffer

_JOBS_PER_PAGE = 20
_DETAIL_DIV_RE = re.compile(r"fs13\s+mt15")
_DATE_EL_RE = re.compile(r"fs13\s+fc_aux")


def _extract_job_posting_description(soup: BeautifulSoup) -> str | None:
    """Extract and clean JobPosting description from application/ld+json scripts."""
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw_json = script.string or script.get_text()
        if not raw_json or not raw_json.strip():
            continue
        try:
            payload = json.loads(raw_json)
        except json.JSONDecodeError:
            continue

        candidates: list[Any] = payload if isinstance(payload, list) else [payload]
        while candidates:
            item = candidates.pop(0)
            if not isinstance(item, dict):
                continue
            graph = item.get("@graph")
            if isinstance(graph, list):
                candidates.extend(graph)
            item_type = item.get("@type")
            is_job_posting = item_type == "JobPosting" or (
                isinstance(item_type, list) and "JobPosting" in item_type
            )
            if not is_job_posting:
                continue
            description = item.get("description")
            if isinstance(description, str) and description.strip():
                cleaned = strip_html_to_text(description)
                return cleaned or None
    return None


class ComputrabajoIngestor(BaseIngestor):
    """Configurable Computrabajo job listing ingestor using httpx and BeautifulSoup."""

    def __init__(
        self,
        config: IngestorConfig,
        env: EnvSettings,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        super().__init__(config=config, env=env)
        self._transport = transport
        self._sleep_fn = sleep_fn

    def _base_url(self) -> str:
        return str(self.config.params.get("base_url") or "").strip().rstrip("/")

    def _timeout(self) -> float:
        return float(self.config.params.get("timeout_seconds", 20.0))

    def _headers(self) -> dict[str, str]:
        language = self.config.params.get("language")
        return build_browser_headers(str(language) if language else "es-419")

    def _extract_modality_and_salary(self, card: Tag) -> tuple[str | None, str | None]:
        detail_div = card.find("div", class_=_DETAIL_DIV_RE)
        if not detail_div:
            return None, None

        salary: str | None = None
        salary_icon = detail_div.find("span", class_="icon i_salary")
        if salary_icon:
            salary_span = salary_icon.find_parent("span", class_="dIB mr10")
            if salary_span:
                salary = salary_span.get_text(strip=True) or None

        modality: str | None = None
        spans = detail_div.find_all("span", class_="dIB mr10")
        if spans:
            candidate = spans[-1].get_text(strip=True) or None
            if candidate and candidate != salary:
                modality = candidate

        return modality, salary

    def _parse_card(self, card: Tag, base_url: str) -> JobOffer | None:
        title_el = card.select_one("h2 a.js-o-link")
        if not title_el:
            return None
        title = title_el.get_text(strip=True)
        if not title:
            return None

        url = clean_offer_url(base_url, str(title_el.get("href") or ""))
        if not url:
            return None

        company_el = card.select_one('p:first-of-type a[href*="empresas"]')
        company = company_el.get_text(strip=True) if company_el else ""
        if not company:
            company = "Unknown"

        location_el = card.select_one("p:nth-of-type(2) span.mr10")
        location = location_el.get_text(strip=True) if location_el else None

        modality, salary = self._extract_modality_and_salary(card)
        date_el = card.find("p", class_=_DATE_EL_RE)
        published_at = parse_relative_date(date_el.get_text(strip=True)) if date_el else None

        external_id = str(card.get("data-id") or "").strip()
        if not external_id:
            external_id = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]

        desc_parts = [part for part in (modality, salary) if part]
        description_raw = " — ".join(desc_parts) if desc_parts else title

        return JobOffer(
            source_id=self.ingestor_id,
            external_id=external_id,
            dedup_hash=compute_dedup_hash(self.ingestor_id, title, company, url),
            title=title,
            company=company,
            url=url,
            location=location or None,
            work_mode=normalize_work_mode(modality),
            description_raw=description_raw,
            published_at=published_at,
            raw_payload={"salary_text": salary} if salary else {},
        )

    def _build_listing_url(self, base_url: str, slug: str, location_slug: str, page: int) -> str:
        path = f"/trabajo-de-{slug}-en-{location_slug}" if location_slug else f"/trabajo-de-{slug}"
        return f"{base_url}{path}?pagina={page}"

    def fetch(self) -> list[JobOffer]:
        base_url = self._base_url()
        if not base_url:
            return []

        queries = resolve_ingestor_queries(self.config, self.active_tracks)
        if not queries:
            return []

        raw_loc_slug = str(self.config.params.get("location_slug") or "").strip()
        location_slug = slugify_search_term(raw_loc_slug) if raw_loc_slug else ""
        max_pages = max(1, int(self.config.params.get("max_pages", 3)))
        min_delay = float(self.config.params.get("min_delay", 1.0))
        max_delay = float(self.config.params.get("max_delay", 3.0))

        offers: list[JobOffer] = []
        seen_urls: set[str] = set()

        with httpx.Client(
            headers=self._headers(),
            timeout=self._timeout(),
            transport=self._transport,
            follow_redirects=True,
        ) as client:
            for query in queries:
                slug = slugify_search_term(query)
                if not slug:
                    continue
                for page in range(1, max_pages + 1):
                    url = self._build_listing_url(base_url, slug, location_slug, page)
                    content = fetch_html_content(
                        client,
                        url,
                        min_delay=min_delay,
                        max_delay=max_delay,
                        sleep_fn=self._sleep_fn,
                    )
                    if content is None:
                        break
                    soup = BeautifulSoup(content, "html.parser")
                    cards = soup.select("article.box_offer")
                    if not cards:
                        break
                    for card in cards:
                        offer = self._parse_card(card, base_url)
                        if offer is None or offer.url in seen_urls:
                            continue
                        seen_urls.add(offer.url)
                        offers.append(offer)
                    if len(cards) < _JOBS_PER_PAGE:
                        break

        return offers

    def fetch_detail(self, url: str) -> str | None:
        cleaned_url = url.strip()
        if not cleaned_url:
            return None
        min_delay = float(self.config.params.get("min_delay", 1.0))
        max_delay = float(self.config.params.get("max_delay", 3.0))
        with httpx.Client(
            headers=self._headers(),
            timeout=self._timeout(),
            transport=self._transport,
            follow_redirects=True,
        ) as client:
            content = fetch_html_content(
                client,
                cleaned_url,
                min_delay=min_delay,
                max_delay=max_delay,
                sleep_fn=self._sleep_fn,
            )
        if content is None:
            return None
        soup = BeautifulSoup(content, "html.parser")
        return _extract_job_posting_description(soup)
