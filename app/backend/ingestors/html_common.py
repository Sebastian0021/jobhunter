"""Shared HTML scraping, URL normalization, date parsing, and query resolution helpers."""

from __future__ import annotations

import json
import logging
import math
import random
import re
import time
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup

from app.backend.ingestors.base import canonicalize_url
from app.shared.contracts import IngestorConfig, TrackProfile
from app.shared.locations import (
    PortalName,
    normalize_location_token,
    translate_locations_for_portal,
)

logger = logging.getLogger(__name__)

DEFAULT_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_ISO_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T\s].*)?$")
_RELATIVE_ES_RE = re.compile(
    r"(?:hace\s+)?(\d+)\s*\+?\s*(min(?:uto)?s?|horas?|d[ií]as?|semanas?|mes(?:es)?)",
    re.IGNORECASE,
)
_RELATIVE_EN_RE = re.compile(
    r"(\d+)\s*\+?\s*(min(?:ute)?s?|hours?|days?|weeks?|months?)\s+ago",
    re.IGNORECASE,
)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_HORIZONTAL_SPACE_RE = re.compile(r"[ \t\r\f\v]+")
_BLOCK_HTML_TAGS = (
    "p",
    "div",
    "li",
    "tr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "section",
    "article",
)


def build_accept_language(language: str | None) -> str:
    """Build a standard Accept-Language HTTP header value."""
    cleaned = (language or "").strip()
    if not cleaned:
        return "en-US,en;q=0.9"
    base = cleaned.split("-")[0].lower()
    if base == "en":
        return f"{cleaned},en;q=0.9" if cleaned.lower() != "en" else "en-US,en;q=0.9"
    if cleaned.lower() == base:
        return f"{cleaned},en;q=0.5"
    return f"{cleaned},{base};q=0.9,en;q=0.5"


def build_browser_headers(language: str | None = None) -> dict[str, str]:
    """Return realistic browser headers for public HTML/SSR job portals."""
    return {
        "User-Agent": DEFAULT_BROWSER_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": build_accept_language(language),
    }


def _offset_from_unit(base_day: datetime, amount: int, unit: str) -> datetime | None:
    lower_unit = unit.lower()
    if lower_unit.startswith("min"):
        return base_day
    if lower_unit.startswith(("hora", "hour")):
        return base_day if amount < 24 else base_day - timedelta(days=amount // 24)
    if lower_unit.startswith(("día", "dia", "day")):
        return base_day - timedelta(days=amount)
    if lower_unit.startswith(("semana", "week")):
        return base_day - timedelta(weeks=amount)
    if lower_unit.startswith(("mes", "month")):
        return base_day - timedelta(days=amount * 30)
    return None


def parse_relative_date(
    text: str | None,
    *,
    reference_dt: datetime | None = None,
) -> datetime | None:
    """Parse Spanish/English relative date labels or ISO dates into UTC datetimes."""
    if not text:
        return None
    cleaned = text.strip()
    if not cleaned:
        return None

    if _ISO_DATE_PREFIX_RE.match(cleaned):
        try:
            parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        except ValueError:
            parsed = None
        if parsed is not None:
            return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)

    ref = reference_dt or datetime.now(UTC)
    ref_utc = ref.replace(tzinfo=UTC) if ref.tzinfo is None else ref.astimezone(UTC)
    base_day = ref_utc.replace(hour=0, minute=0, second=0, microsecond=0)

    lower = cleaned.lower()
    if lower in {"hoy", "justo ahora", "ahora", "today", "just posted", "just now"} or any(
        phrase in lower for phrase in ("nuevo empleo", "just posted", "active today")
    ):
        return base_day
    if lower in {"ayer", "yesterday"}:
        return base_day - timedelta(days=1)
    if "30+" in lower or "30 +" in lower:
        return base_day - timedelta(days=30)

    for pattern in (_RELATIVE_ES_RE, _RELATIVE_EN_RE):
        match = pattern.search(lower)
        if match:
            return _offset_from_unit(base_day, int(match.group(1)), match.group(2))

    return None


def clean_offer_url(
    base_url: str,
    href: str | None,
    *,
    keep_query_keys: frozenset[str] = frozenset(),
) -> str | None:
    """Resolve a relative href against base_url, strip fragments, and keep selected query keys."""
    if not href:
        return None
    stripped = href.strip()
    if not stripped:
        return None

    absolute = urljoin(base_url, stripped)
    parts = urlsplit(absolute)
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return None

    keep_lower = {key.lower() for key in keep_query_keys}
    filtered_query = (
        [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=False)
            if k.lower() in keep_lower
        ]
        if keep_lower
        else []
    )
    rebuilt = urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            parts.path,
            urlencode(filtered_query),
            "",
        )
    )
    return canonicalize_url(rebuilt)


def slugify_search_term(term: str) -> str:
    """Convert a search phrase into an ASCII URL slug without diacritics."""
    decomposed = unicodedata.normalize("NFKD", term)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _NON_ALNUM_RE.sub("-", ascii_only.lower()).strip("-")


def strip_html_to_text(raw_html: str) -> str:
    """Extract clean, normalized plain text from an HTML fragment."""
    if not raw_html or not raw_html.strip():
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    for hidden in soup.find_all(["script", "style", "noscript"]):
        hidden.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for tag in soup.find_all(_BLOCK_HTML_TAGS):
        tag.insert_before("\n")
        tag.insert_after("\n")

    lines = [_HORIZONTAL_SPACE_RE.sub(" ", line).strip() for line in soup.get_text().splitlines()]
    return "\n".join(line for line in lines if line)


def extract_job_posting_description(soup: BeautifulSoup) -> str | None:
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


def polite_delay(
    min_delay: float,
    max_delay: float,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    """Sleep a randomized polite interval between requests using an injectable sleep function."""
    low = max(0.0, float(min_delay))
    high = max(low, float(max_delay))
    if high <= 0.0:
        return
    delay = low if low == high else random.uniform(low, high)
    sleep_fn(delay)


@dataclass(frozen=True)
class HtmlFetchResult:
    """Structured outcome of an HTML GET request with retry/rate-limit metadata."""

    content: bytes | None
    status_code: int | None
    attempts: int
    rate_limited: bool = False
    error: str | None = None


def _parse_retry_after_seconds(raw_header: str | None, max_seconds: float) -> float | None:
    if raw_header is None:
        return None
    cleaned = raw_header.strip()
    if not cleaned:
        return None
    try:
        parsed = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(parsed) or parsed < 0.0:
        return None
    return min(parsed, max_seconds)


def fetch_html_with_status(
    client: httpx.Client,
    url: str,
    *,
    min_delay: float = 0.0,
    max_delay: float = 0.0,
    max_retries: int = 0,
    retry_backoff_seconds: float = 2.0,
    max_retry_after_seconds: float = 60.0,
    retry_statuses: tuple[int, ...] = (429, 503),
    sleep_fn: Callable[[float], None] = time.sleep,
) -> HtmlFetchResult:
    """Perform a polite GET request with Retry-After and exponential backoff on transient errors."""
    polite_delay(min_delay, max_delay, sleep_fn=sleep_fn)
    retries = max(0, int(max_retries))
    base_backoff = max(0.0, float(retry_backoff_seconds))
    max_cap = max(0.0, float(max_retry_after_seconds))

    for attempt in range(retries + 1):
        try:
            response = client.get(url)
            if response.status_code in retry_statuses:
                if attempt < retries:
                    retry_after = _parse_retry_after_seconds(
                        response.headers.get("Retry-After"),
                        max_cap,
                    )
                    if retry_after is not None:
                        wait = retry_after
                    else:
                        jitter = random.uniform(0.0, min(1.0, base_backoff * 0.25))
                        wait = min(max_cap, base_backoff * (2**attempt) + jitter)
                    logger.warning(
                        "HTTP %s fetching %s (attempt %d/%d); retrying in %.2fs",
                        response.status_code,
                        url,
                        attempt + 1,
                        retries + 1,
                        wait,
                    )
                    sleep_fn(wait)
                    continue
                logger.warning(
                    "HTTP %s fetching %s after %d attempt(s)",
                    response.status_code,
                    url,
                    attempt + 1,
                )
                return HtmlFetchResult(
                    content=None,
                    status_code=response.status_code,
                    attempts=attempt + 1,
                    rate_limited=(response.status_code == 429),
                    error=f"HTTP {response.status_code}",
                )

            response.raise_for_status()
            return HtmlFetchResult(
                content=response.content,
                status_code=response.status_code,
                attempts=attempt + 1,
            )
        except httpx.HTTPStatusError as exc:
            logger.warning("HTTP error fetching %s: %s", url, exc)
            return HtmlFetchResult(
                content=None,
                status_code=exc.response.status_code,
                attempts=attempt + 1,
                rate_limited=(exc.response.status_code == 429),
                error=str(exc),
            )
        except httpx.HTTPError as exc:
            logger.warning("HTTP error fetching %s: %s", url, exc)
            return HtmlFetchResult(
                content=None,
                status_code=None,
                attempts=attempt + 1,
                rate_limited=False,
                error=str(exc),
            )

    return HtmlFetchResult(content=None, status_code=None, attempts=retries + 1)


def fetch_html_content(
    client: httpx.Client,
    url: str,
    *,
    min_delay: float = 0.0,
    max_delay: float = 0.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> bytes | None:
    """Perform a polite GET request returning response bytes or None on HTTP errors."""
    return fetch_html_with_status(
        client,
        url,
        min_delay=min_delay,
        max_delay=max_delay,
        sleep_fn=sleep_fn,
    ).content


def _clean_optional_str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _clean_str_list(values: Any) -> list[str]:
    if not isinstance(values, Iterable) or isinstance(values, (str, bytes)):
        return []
    result: list[str] = []
    for item in values:
        cleaned = _clean_optional_str(item)
        if cleaned:
            result.append(cleaned)
    return result


def iter_linked_enabled_tracks(
    config: IngestorConfig,
    tracks: Sequence[TrackProfile],
) -> list[TrackProfile]:
    """Return enabled tracks linked to this ingestor (or open to all ingestors)."""
    linked: list[TrackProfile] = []
    for track in tracks:
        if not track.enabled:
            continue
        if track.ingestors and config.id not in track.ingestors:
            continue
        linked.append(track)
    return linked


def _track_queries(track: TrackProfile) -> list[str]:
    explicit = _clean_str_list(getattr(track, "search_queries", []))
    if explicit:
        return explicit
    return _clean_str_list(track.target_roles)


def resolve_ingestor_queries(
    config: IngestorConfig,
    tracks: Sequence[TrackProfile] = (),
) -> list[str]:
    """Resolve deduplicated search queries from ingestor params and enabled linked tracks."""
    candidates = _clean_str_list(config.params.get("search_terms"))
    for track in iter_linked_enabled_tracks(config, tracks):
        candidates.extend(_track_queries(track))

    deduped: list[str] = []
    seen: set[str] = set()
    for term in candidates:
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(term)
    return deduped


def _dedupe_pairs(pairs: Iterable[tuple[str, str | None]]) -> list[tuple[str, str | None]]:
    deduped: list[tuple[str, str | None]] = []
    seen: set[tuple[str, str]] = set()
    for query, location in pairs:
        key = (normalize_location_token(query), normalize_location_token(location))
        if key in seen:
            continue
        seen.add(key)
        deduped.append((query, location))
    return deduped


def _parse_explicit_query_pair(
    entry: Any,
    default_location: str | None,
) -> tuple[str, str | None] | None:
    if isinstance(entry, dict):
        kw = _clean_optional_str(entry.get("keywords") or entry.get("query"))
        if not kw:
            return None
        loc = (
            _clean_optional_str(entry.get("location")) if "location" in entry else default_location
        )
        return (kw, loc)
    if isinstance(entry, (list, tuple)) and entry:
        kw = _clean_optional_str(entry[0])
        if not kw:
            return None
        loc = _clean_optional_str(entry[1]) if len(entry) >= 2 else default_location
        return (kw, loc)
    kw = _clean_optional_str(entry)
    return (kw, default_location) if kw else None


def resolve_ingestor_query_location_pairs(
    config: IngestorConfig,
    tracks: Sequence[TrackProfile] = (),
) -> list[tuple[str, str | None]]:
    """Resolve deduplicated (query, location) pairs from params or enabled linked tracks."""
    param_location = _clean_optional_str(config.params.get("location"))
    raw_queries = config.params.get("queries")
    if (
        isinstance(raw_queries, Sequence)
        and not isinstance(raw_queries, (str, bytes))
        and raw_queries
    ):
        explicit_pairs = [
            pair
            for entry in raw_queries
            if (pair := _parse_explicit_query_pair(entry, param_location)) is not None
        ]
        if explicit_pairs:
            return _dedupe_pairs(explicit_pairs)

    linked_tracks = iter_linked_enabled_tracks(config, tracks)
    default_location = param_location
    if default_location is None:
        for track in linked_tracks:
            track_locations = _clean_str_list(track.locations)
            if track_locations:
                default_location = track_locations[0]
                break

    pairs: list[tuple[str, str | None]] = [
        (term, default_location) for term in _clean_str_list(config.params.get("search_terms"))
    ]
    for track in linked_tracks:
        track_locations = _clean_str_list(track.locations)
        track_location = param_location or (track_locations[0] if track_locations else None)
        for query in _track_queries(track):
            pairs.append((query, track_location))

    return _dedupe_pairs(pairs)


def resolve_portal_query_locations(
    config: IngestorConfig,
    tracks: Sequence[TrackProfile] = (),
    *,
    portal: PortalName,
    fallback_param_key: str = "location",
) -> list[tuple[str, str | None]]:
    """Resolve deduplicated (query, portal_location) pairs translating smart location presets."""
    raw_fallback = _clean_optional_str(config.params.get(fallback_param_key))
    if portal == "linkedin_guest":
        raw_queries = config.params.get("queries")
        if (
            isinstance(raw_queries, Sequence)
            and not isinstance(raw_queries, (str, bytes))
            and raw_queries
        ):
            explicit_pairs = [
                pair
                for entry in raw_queries
                if (pair := _parse_explicit_query_pair(entry, raw_fallback)) is not None
            ]
            if explicit_pairs:
                return _dedupe_pairs(explicit_pairs)

    if portal == "computrabajo":
        fallback_loc: str | None = (
            (slugify_search_term(raw_fallback) or None) if raw_fallback else None
        )
    else:
        fallback_loc = raw_fallback

    linked_tracks = iter_linked_enabled_tracks(config, tracks)

    all_track_locations: list[str] = []
    for track in linked_tracks:
        all_track_locations.extend(_clean_str_list(track.locations))

    if all_track_locations:
        translated_shared = translate_locations_for_portal(all_track_locations, portal)
        search_term_locations: list[str | None] = (
            list(translated_shared) if translated_shared else [fallback_loc]
        )
    else:
        search_term_locations = [fallback_loc]

    pairs: list[tuple[str, str | None]] = [
        (term, loc)
        for term in _clean_str_list(config.params.get("search_terms"))
        for loc in search_term_locations
    ]

    for track in linked_tracks:
        raw_track_locs = _clean_str_list(track.locations)
        if raw_track_locs:
            translated_track_locs = translate_locations_for_portal(raw_track_locs, portal)
            track_locations: list[str | None] = (
                list(translated_track_locs) if translated_track_locs else [fallback_loc]
            )
        else:
            track_locations = [fallback_loc]
        for query in _track_queries(track):
            for loc in track_locations:
                pairs.append((query, loc))

    return _dedupe_pairs(pairs)
