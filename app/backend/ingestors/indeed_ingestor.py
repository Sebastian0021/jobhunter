"""Indeed SSR HTML ingestor using curl_cffi TLS impersonation (zero global state)."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from bs4 import BeautifulSoup, Tag
from curl_cffi import requests as curl_requests

from app.backend.ingestors.base import BaseIngestor, compute_dedup_hash, normalize_work_mode
from app.backend.ingestors.html_common import (
    build_accept_language,
    parse_relative_date,
    polite_delay,
    resolve_portal_query_locations,
    strip_html_to_text,
)
from app.shared.config import EnvSettings
from app.shared.contracts import IngestorConfig, JobOffer

logger = logging.getLogger(__name__)

_JOBS_PER_PAGE = 10
_MOSAIC_MARKER = 'window.mosaic.providerData["mosaic-provider-jobcards"]'
_VALID_JK_RE = re.compile(r"^[0-9a-f]{16}$")
_NEXT_PAGE_RE = re.compile(r"Next|Siguiente", re.IGNORECASE)
_RELATIVE_DATE_HINTS = (
    "hace",
    "hoy",
    "ayer",
    "día",
    "dia",
    "semana",
    "mes",
    "hora",
    "minuto",
    "nuevo empleo",
    "ago",
    "today",
    "yesterday",
    "just posted",
)
_SNIPPET_SELECTORS = (
    '[data-testid="belowJobSnippet"]',
    '[data-testid="slider_sub_item"]',
    'div[class*="snippet"]',
    "div.job-snippet",
    'ul[class*="summary"]',
    '[data-testid="timing-attribute"]',
)


def extract_mosaic_jobcards_json(html: str) -> dict[str, Any] | None:
    """Parse Indeed's embedded mosaic-provider-jobcards JSON using balanced brace scanning."""
    if not html:
        return None
    marker_idx = html.find(_MOSAIC_MARKER)
    if marker_idx == -1:
        return None
    start = html.find("{", marker_idx)
    if start == -1:
        return None

    depth = 0
    in_string = False
    escape = False
    end = -1
    for idx in range(start, len(html)):
        ch = html[idx]
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = idx + 1
                break

    if end == -1 or depth != 0:
        return None
    try:
        parsed = json.loads(html[start:end])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _index_mosaic_results(mosaic_data: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not mosaic_data:
        return {}
    results = (
        mosaic_data.get("metaData", {}).get("mosaicProviderJobCardsModel", {}).get("results", [])
    )
    if not isinstance(results, list):
        return {}
    indexed: dict[str, dict[str, Any]] = {}
    for entry in results:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("jobkey") or "").strip()
        if key:
            indexed[key] = entry
    return indexed


def _parse_pub_date_from_json(json_job: dict[str, Any] | None) -> datetime | None:
    if not json_job:
        return None
    pub_date_ms = json_job.get("pubDate")
    if (
        isinstance(pub_date_ms, int | float)
        and not isinstance(pub_date_ms, bool)
        and pub_date_ms > 0
    ):
        try:
            return datetime.fromtimestamp(pub_date_ms / 1000.0, tz=UTC)
        except (OSError, OverflowError, ValueError):
            pass
    rel_text = json_job.get("formattedRelativeTime")
    return parse_relative_date(str(rel_text)) if rel_text else None


def _extract_card_date(card: Tag, json_job: dict[str, Any] | None) -> datetime | None:
    published = _parse_pub_date_from_json(json_job)
    if published is not None:
        return published
    date_el = card.select_one('[data-testid*="date"], [data-testid*="time"]')
    if date_el:
        parsed = parse_relative_date(date_el.get_text(strip=True))
        if parsed is not None:
            return parsed
    for node in card.find_all(["span", "div"]):
        text = node.get_text(strip=True)
        lowered = text.lower()
        if any(hint in lowered for hint in _RELATIVE_DATE_HINTS):
            parsed = parse_relative_date(text)
            if parsed is not None:
                return parsed
    return None


def _extract_snippet(card: Tag) -> str | None:
    for selector in _SNIPPET_SELECTORS:
        el = card.select_one(selector)
        if el:
            text = el.get_text(separator=" ", strip=True)
            if text:
                return text[:400]
    return None


def _extract_text_value(raw: Any) -> str | None:
    if isinstance(raw, str):
        cleaned = raw.strip()
        return cleaned or None
    if isinstance(raw, dict):
        for key in ("text", "formattedSalary", "label"):
            val = raw.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


class IndeedCffiIngestor(BaseIngestor):
    """Indeed job listing ingestor backed by curl_cffi TLS impersonation."""

    def __init__(
        self,
        config: IngestorConfig,
        env: EnvSettings,
        *,
        http_get: Callable[..., Any] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        super().__init__(config=config, env=env)
        self._http_get = http_get
        self._sleep_fn = sleep_fn

    def _base_url(self) -> str:
        return str(self.config.params.get("base_url") or "").strip().rstrip("/")

    def _headers(self) -> dict[str, str]:
        language = self.config.params.get("language")
        lang_value = str(language) if language else "es-419"
        return {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": build_accept_language(lang_value),
        }

    def _impersonate(self) -> str:
        return str(self.config.params.get("impersonate") or "chrome").strip()

    def _timeout(self) -> float:
        return float(self.config.params.get("timeout_seconds", 20.0))

    def _delays(self) -> tuple[float, float]:
        return (
            float(self.config.params.get("min_delay", 2.0)),
            float(self.config.params.get("max_delay", 5.0)),
        )

    def _request_html(self, url: str, getter: Callable[..., Any]) -> str | None:
        min_delay, max_delay = self._delays()
        polite_delay(min_delay, max_delay, sleep_fn=self._sleep_fn)
        try:
            response = getter(
                url,
                impersonate=self._impersonate(),
                timeout=self._timeout(),
                headers=self._headers(),
            )
            if response is None:
                return None
            if hasattr(response, "raise_for_status"):
                response.raise_for_status()
            if isinstance(response, str):
                return response
            text = getattr(response, "text", None)
            return str(text) if text is not None else None
        except Exception as exc:
            logger.warning("Indeed request failed for %s: %s", url, exc)
            return None

    def _session_ctx(self) -> Any:
        if self._http_get is not None:
            return nullcontext(self._http_get)
        return curl_requests.Session()

    def _parse_card(
        self,
        card: Tag,
        base_url: str,
        mosaic_by_jk: dict[str, dict[str, Any]],
    ) -> JobOffer | None:
        title_link = card.select_one("h2.jobTitle a, h3.jobTitle a")
        if not title_link:
            return None

        job_key = str(title_link.get("data-jk") or "").strip()
        if job_key.startswith("890abcdef") or not _VALID_JK_RE.fullmatch(job_key):
            return None

        title_span = title_link.find("span", id=lambda x: bool(x) and str(x).startswith("jobTitle"))
        title = (title_span or title_link).get_text(strip=True)
        if not title:
            return None

        url = f"{base_url}/viewjob?jk={job_key}"
        json_job = mosaic_by_jk.get(job_key)

        company_el = card.select_one('span[data-testid="company-name"]')
        company = (company_el.get_text(strip=True) if company_el else "") or (
            _extract_text_value(json_job.get("company")) if json_job else None
        )
        company = company or "Unknown"

        loc_el = card.select_one('div[data-testid="text-location"]')
        location = (loc_el.get_text(strip=True) if loc_el else "") or (
            _extract_text_value(json_job.get("formattedLocation")) if json_job else None
        )

        salary_el = card.select_one('[data-testid*="salary"], span[class*="salary"]')
        salary = (salary_el.get_text(strip=True) if salary_el else "") or (
            _extract_text_value(json_job.get("salary")) if json_job else None
        )

        published_at = _extract_card_date(card, json_job)
        snippet = _extract_snippet(card)
        desc_parts = [part for part in (snippet, salary) if part]
        description_raw = " — ".join(desc_parts) if desc_parts else title
        work_mode = normalize_work_mode(f"{title} {location or ''} {snippet or ''}")

        return JobOffer(
            source_id=self.ingestor_id,
            external_id=job_key,
            dedup_hash=compute_dedup_hash(self.ingestor_id, title, company, url),
            title=title,
            company=company,
            url=url,
            location=location or None,
            work_mode=work_mode,
            description_raw=description_raw,
            published_at=published_at,
            raw_payload={"salary_text": salary} if salary else {},
        )

    def fetch(self) -> list[JobOffer]:
        base_url = self._base_url()
        if not base_url:
            return []

        pairs = resolve_portal_query_locations(
            self.config,
            self.active_tracks,
            portal="indeed_cffi",
            fallback_param_key="location",
        )
        if not pairs:
            return []

        max_pages = max(1, int(self.config.params.get("max_pages", 3)))
        offers: list[JobOffer] = []
        seen_ids: set[str] = set()

        with self._session_ctx() as ctx:
            getter = ctx if self._http_get is not None else ctx.get
            for query, location in pairs:
                for page in range(max_pages):
                    params: dict[str, str | int] = {"q": query, "start": page * _JOBS_PER_PAGE}
                    if location:
                        params["l"] = location
                    url = f"{base_url}/jobs?{urlencode(params)}"
                    html = self._request_html(url, getter)
                    if not html:
                        break

                    mosaic_by_jk = _index_mosaic_results(extract_mosaic_jobcards_json(html))
                    soup = BeautifulSoup(html, "html.parser")
                    cards = soup.select("div.cardOutline.tapItem")
                    if not cards:
                        break

                    for card in cards:
                        offer = self._parse_card(card, base_url, mosaic_by_jk)
                        if offer is None or offer.external_id in seen_ids:
                            continue
                        seen_ids.add(offer.external_id)
                        offers.append(offer)

                    if len(cards) < _JOBS_PER_PAGE:
                        break
                    pagination = soup.find("nav", {"aria-label": "pagination"})
                    if not pagination or not pagination.find("a", {"aria-label": _NEXT_PAGE_RE}):
                        break

        return offers

    def fetch_detail(self, url: str) -> str | None:
        cleaned_url = url.strip()
        if not cleaned_url:
            return None
        with self._session_ctx() as ctx:
            getter = ctx if self._http_get is not None else ctx.get
            html = self._request_html(cleaned_url, getter)
        if not html:
            return None
        soup = BeautifulSoup(html, "html.parser")
        container = soup.select_one("#jobDescriptionText")
        if not container:
            return None
        cleaned = strip_html_to_text(str(container))
        return cleaned or None
