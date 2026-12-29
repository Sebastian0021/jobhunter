"""Configurable HTML table job board ingestor (AEOK-style legacy boards)."""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable

import httpx
from bs4 import BeautifulSoup, Tag

from app.backend.ingestors.base import BaseIngestor, compute_dedup_hash, normalize_work_mode
from app.backend.ingestors.html_common import (
    build_browser_headers,
    fetch_html_content,
)
from app.shared.config import EnvSettings
from app.shared.contracts import IngestorConfig, JobOffer

_TITLE_PREFIX_RE = re.compile(r"^se\s*buscan?:\s*", re.IGNORECASE)
_LOCATION_PATTERNS = (
    re.compile(r"ubicaci[oó]n:\s*(.+?)(?:\n|$)", re.IGNORECASE),
    re.compile(r"lugar:\s*(.+?)(?:\n|$)", re.IGNORECASE),
    re.compile(r"location:\s*(.+?)(?:\n|$)", re.IGNORECASE),
    re.compile(r"zona:\s*(.+?)(?:\n|$)", re.IGNORECASE),
)
_IGNORED_COMPANY_PREFIXES = ("se buscan", "la dirección", "la direccion", "nota:")
_CONTACT_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


def _extract_contact_email(table: Tag, description: str) -> str | None:
    for anchor in table.find_all("a", href=True):
        href = str(anchor.get("href") or "").strip()
        if href.lower().startswith("mailto:"):
            candidate = href[7:].split("?", 1)[0].strip()
            match = _CONTACT_EMAIL_RE.search(candidate)
            if match:
                return match.group(0).lower()
    if description:
        match = _CONTACT_EMAIL_RE.search(description)
        if match:
            return match.group(0).lower()
    return None


def _extract_location(text: str, extra_hints: list[str]) -> str | None:
    for pattern in _LOCATION_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(1).strip() or None
    lowered = text.casefold()
    for hint in extra_hints:
        if hint.casefold() in lowered:
            return hint
    return None


def _guess_company(description: str) -> str:
    for raw_line in description.splitlines()[:5]:
        line = raw_line.strip()
        if not (10 < len(line) < 120):
            continue
        if line.casefold().startswith(_IGNORED_COMPANY_PREFIXES):
            continue
        return line
    return "Unknown"


class AeokIngestor(BaseIngestor):
    """Single-page table-based HTML job board ingestor with configurable URL and encoding."""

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

    def _parse_table(self, table: Tag, base_url: str, location_hints: list[str]) -> JobOffer | None:
        title_cell = table.find("td", {"bgcolor": "#CCCCCC"}) or table.find("td", bgcolor=True)
        if not title_cell:
            return None

        strong = title_cell.find("strong")
        raw_title = strong.get_text(strip=True) if strong else title_cell.get_text(strip=True)
        title = _TITLE_PREFIX_RE.sub("", raw_title).strip()
        if not title:
            return None

        description = ""
        for td in table.find_all("td", colspan="2"):
            candidate = td.get_text(separator="\n", strip=True)
            if len(candidate) > 50 and len(candidate) > len(description):
                description = candidate

        company = _guess_company(description) if description else "Unknown"
        digest_input = f"{title.casefold()}|{company.casefold()}"
        short_hash = hashlib.sha1(digest_input.encode("utf-8")).hexdigest()[:12]
        external_id = f"aeok-{short_hash}"
        url = f"{base_url}#{external_id}"
        location = _extract_location(description, location_hints) if description else None
        contact_email = _extract_contact_email(table, description)

        return JobOffer(
            source_id=self.ingestor_id,
            external_id=external_id,
            dedup_hash=compute_dedup_hash(self.ingestor_id, title, company, url),
            title=title,
            company=company,
            url=url,
            location=location,
            work_mode=normalize_work_mode(f"{title} {location or ''} {description[:200]}"),
            description_raw=(description[:2000] if description else title),
            published_at=None,
            raw_payload={"contact_email": contact_email} if contact_email else {},
        )

    def fetch(self) -> list[JobOffer]:
        url = str(self.config.params.get("url") or "").strip()
        if not url:
            return []

        encoding = str(self.config.params.get("encoding") or "latin-1").strip()
        timeout = float(self.config.params.get("timeout_seconds", 20.0))
        language = self.config.params.get("language")
        min_delay = float(self.config.params.get("min_delay", 0.0))
        max_delay = float(self.config.params.get("max_delay", 0.0))
        raw_hints = self.config.params.get("location_hints") or []
        location_hints = [str(item).strip() for item in raw_hints if str(item).strip()]

        with httpx.Client(
            headers=build_browser_headers(str(language) if language else "es-419"),
            timeout=timeout,
            transport=self._transport,
            follow_redirects=True,
        ) as client:
            content = fetch_html_content(
                client,
                url,
                min_delay=min_delay,
                max_delay=max_delay,
                sleep_fn=self._sleep_fn,
            )

        if content is None:
            return []

        html = content.decode(encoding, errors="replace")
        soup = BeautifulSoup(html, "html.parser")
        tables = soup.find_all("table", attrs={"width": "560"})

        offers: list[JobOffer] = []
        seen_ids: set[str] = set()
        for table in tables:
            offer = self._parse_table(table, url, location_hints)
            if offer is None or offer.external_id in seen_ids:
                continue
            seen_ids.add(offer.external_id)
            offers.append(offer)
        return offers
