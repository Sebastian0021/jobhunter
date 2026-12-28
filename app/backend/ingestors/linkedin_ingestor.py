"""LinkedIn public guest HTML API ingestor (no login, cookies, or browser automation)."""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable
from urllib.parse import urlencode

import httpx
from bs4 import BeautifulSoup, Tag

from app.backend.ingestors.base import BaseIngestor, compute_dedup_hash, normalize_work_mode
from app.backend.ingestors.html_common import (
    build_browser_headers,
    clean_offer_url,
    fetch_html_content,
    parse_relative_date,
    resolve_ingestor_query_location_pairs,
    strip_html_to_text,
)
from app.shared.config import EnvSettings
from app.shared.contracts import IngestorConfig, JobOffer

DEFAULT_LINKEDIN_SEARCH_URL = (
    "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
)
DEFAULT_LINKEDIN_DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting"

_JOBS_PER_PAGE_THRESHOLD = 20
_PAGE_OFFSET_STEP = 25
_JOB_ID_RE = re.compile(r"/view/(?:[^/?#]*-)?(\d+)(?:[/?#]|$)")


def _extract_linkedin_job_id(url: str | None, entity_urn: str) -> str | None:
    if entity_urn:
        tail = entity_urn.split(":")[-1].strip()
        if tail.isdigit():
            return tail
    if url:
        match = _JOB_ID_RE.search(url)
        if match:
            return match.group(1)
    return None


class LinkedInGuestIngestor(BaseIngestor):
    """Read-only LinkedIn guest API ingestor using httpx and BeautifulSoup."""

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
        raw = str(self.config.params.get("base_url") or DEFAULT_LINKEDIN_SEARCH_URL)
        return raw.strip().rstrip("/")

    def _detail_base_url(self) -> str:
        raw = str(self.config.params.get("detail_base_url") or DEFAULT_LINKEDIN_DETAIL_URL)
        return raw.strip().rstrip("/")

    def _timeout(self) -> float:
        return float(self.config.params.get("timeout_seconds", 20.0))

    def _headers(self) -> dict[str, str]:
        language = self.config.params.get("language")
        return build_browser_headers(str(language) if language else None)

    def _parse_card(self, card: Tag, base_url: str) -> JobOffer | None:
        title_el = card.find("h3", class_="base-search-card__title")
        title = title_el.get_text(strip=True) if title_el else ""
        if not title:
            return None

        company_el = card.find("h4", class_="base-search-card__subtitle")
        company = company_el.get_text(strip=True) if company_el else ""
        if not company:
            company = "Unknown"

        loc_el = card.find("span", class_="job-search-card__location")
        location = loc_el.get_text(strip=True) if loc_el else None

        link_el = card.find("a", class_="base-card__full-link")
        raw_href = str(link_el.get("href") or "") if link_el else ""
        url = clean_offer_url(base_url, raw_href)
        if not url:
            return None

        time_el = card.find("time")
        raw_date = None
        if time_el:
            raw_date = str(time_el.get("datetime") or "").strip() or time_el.get_text(strip=True)
        published_at = parse_relative_date(raw_date)

        entity_urn = str(card.get("data-entity-urn") or "").strip()
        job_id = _extract_linkedin_job_id(url, entity_urn)
        external_id = (
            f"linkedin-{job_id}"
            if job_id
            else f"linkedin-{hashlib.sha1(url.encode('utf-8')).hexdigest()[:12]}"
        )

        desc_parts = [part for part in (title, company, location) if part]
        description_raw = " — ".join(desc_parts)
        work_mode = normalize_work_mode(f"{title} {location or ''}")

        return JobOffer(
            source_id=self.ingestor_id,
            external_id=external_id,
            dedup_hash=compute_dedup_hash(self.ingestor_id, title, company, url),
            title=title,
            company=company,
            url=url,
            location=location or None,
            work_mode=work_mode,
            description_raw=description_raw,
            published_at=published_at,
        )

    def fetch(self) -> list[JobOffer]:
        pairs = resolve_ingestor_query_location_pairs(self.config, self.active_tracks)
        if not pairs:
            return []

        base_url = self._base_url()
        max_pages = max(1, int(self.config.params.get("max_pages", 2)))
        min_delay = float(self.config.params.get("min_delay", 2.0))
        max_delay = float(self.config.params.get("max_delay", 5.0))

        offers: list[JobOffer] = []
        seen_ids: set[str] = set()

        with httpx.Client(
            headers=self._headers(),
            timeout=self._timeout(),
            transport=self._transport,
            follow_redirects=True,
        ) as client:
            for keywords, location in pairs:
                for page in range(max_pages):
                    query_params: dict[str, str | int] = {
                        "keywords": keywords,
                        "start": page * _PAGE_OFFSET_STEP,
                    }
                    if location:
                        query_params["location"] = location
                    url = f"{base_url}?{urlencode(query_params)}"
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
                    cards = soup.find_all("div", class_="base-search-card")
                    if not cards:
                        break
                    for card in cards:
                        offer = self._parse_card(card, base_url)
                        if offer is None or offer.external_id in seen_ids:
                            continue
                        seen_ids.add(offer.external_id)
                        offers.append(offer)
                    if len(cards) < _JOBS_PER_PAGE_THRESHOLD:
                        break

        return offers

    def fetch_detail(self, url: str) -> str | None:
        job_id = _extract_linkedin_job_id(url.strip(), "")
        if not job_id:
            return None
        detail_url = f"{self._detail_base_url()}/{job_id}"
        min_delay = float(self.config.params.get("min_delay", 2.0))
        max_delay = float(self.config.params.get("max_delay", 5.0))
        with httpx.Client(
            headers=self._headers(),
            timeout=self._timeout(),
            transport=self._transport,
            follow_redirects=True,
        ) as client:
            content = fetch_html_content(
                client,
                detail_url,
                min_delay=min_delay,
                max_delay=max_delay,
                sleep_fn=self._sleep_fn,
            )
        if content is None:
            return None
        soup = BeautifulSoup(content, "html.parser")
        markup = soup.select_one(".show-more-less-html__markup")
        if not markup:
            return None
        cleaned = strip_html_to_text(str(markup))
        return cleaned or None
