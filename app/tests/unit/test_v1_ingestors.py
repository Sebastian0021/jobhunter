from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

from app.backend.ingestors import (
    AeokIngestor,
    ComputrabajoIngestor,
    LinkedInGuestIngestor,
    default_registry,
)
from app.shared.config import EnvSettings
from app.shared.contracts import IngestorConfig, TrackProfile, WorkMode

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "html"


def _read_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def _noop_sleep(_seconds: float) -> None:
    return None


def test_default_registry_includes_v1_html_ingestors() -> None:
    known = default_registry().known_types()
    assert {"computrabajo", "linkedin_guest", "aeok"}.issubset(known)


def test_computrabajo_returns_empty_without_base_url() -> None:
    called = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, text="")

    cfg = IngestorConfig(
        id="ct-empty",
        type="computrabajo",
        enabled=True,
        params={"search_terms": ["python"]},
    )
    ingestor = ComputrabajoIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=_noop_sleep,
    )
    assert ingestor.fetch() == []
    assert not called


def test_computrabajo_builds_location_slug_stops_early_and_deduplicates() -> None:
    listing_html = _read_fixture("computrabajo_listing.html")
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(200, text=listing_html)

    cfg = IngestorConfig(
        id="ct-regional",
        type="computrabajo",
        enabled=True,
        params={
            "base_url": "https://portal-ct.test/",
            "search_terms": ["técnico electrónico"],
            "location_slug": "Capital Federal",
            "max_pages": 3,
            "language": "es-419",
        },
    )
    ingestor = ComputrabajoIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=_noop_sleep,
    )
    offers = ingestor.fetch()

    assert requested_urls == [
        "https://portal-ct.test/trabajo-de-tecnico-electronico-en-capital-federal?pagina=1"
    ]
    assert len(offers) == 2

    first = offers[0]
    assert first.source_id == "ct-regional"
    assert first.external_id == "CT-1001"
    assert first.title == "Técnico Electrónico Senior"
    assert first.company == "ElectroLab SA"
    assert first.location == "Capital Federal"
    assert first.work_mode == WorkMode.REMOTE
    assert first.url == (
        "https://portal-ct.test/ofertas-de-trabajo/"
        "oferta-de-trabajo-de-tecnico-electronico-en-capital-federal-CT1001.html"
    )
    assert "$ 1.200.000" in first.description_raw
    expected_date = datetime.now(UTC).date() - timedelta(days=2)
    assert first.published_at is not None
    assert first.published_at.date() == expected_date

    second = offers[1]
    assert second.external_id == "CT-1002"
    assert second.work_mode == WorkMode.ONSITE


def test_computrabajo_uses_active_tracks_queries_when_params_omit_terms() -> None:
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(200, text="<html><body></body></html>")

    cfg = IngestorConfig(
        id="ct-track",
        type="computrabajo",
        enabled=True,
        params={"base_url": "https://portal-ct.test"},
    )
    ingestor = ComputrabajoIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=_noop_sleep,
    )
    ingestor.set_active_tracks(
        [
            TrackProfile(
                track_id="ops-track",
                enabled=True,
                ingestors=["ct-track"],
                target_roles=["Técnico Industrial"],
            )
        ]
    )
    assert ingestor.fetch() == []
    assert requested_urls == ["https://portal-ct.test/trabajo-de-tecnico-industrial?pagina=1"]


def test_computrabajo_fetch_detail_extracts_ld_json_job_posting() -> None:
    detail_html = _read_fixture("computrabajo_detail.html")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=detail_html)

    cfg = IngestorConfig(
        id="ct-detail",
        type="computrabajo",
        enabled=True,
        params={"base_url": "https://portal-ct.test"},
    )
    ingestor = ComputrabajoIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=_noop_sleep,
    )
    text = ingestor.fetch_detail("https://portal-ct.test/ofertas-de-trabajo/CT1001.html")
    assert text is not None
    assert "<" not in text
    assert "técnico electrónico" in text
    assert "PLC y mantenimiento industrial" in text
    assert "Osciloscopio y soldadura SMD" in text


def test_linkedin_guest_encodes_queries_parses_cards_and_fetches_detail() -> None:
    listing_html = _read_fixture("linkedin_guest_listing.html")
    detail_html = _read_fixture("linkedin_guest_detail.html")
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        if "/jobPosting/4123456789" in request.url.path:
            return httpx.Response(200, text=detail_html)
        return httpx.Response(200, text=listing_html)

    cfg = IngestorConfig(
        id="li-guest",
        type="linkedin_guest",
        enabled=True,
        params={
            "base_url": "https://linkedin.test/jobs-guest/jobs/api/seeMoreJobPostings/search",
            "detail_base_url": "https://linkedin.test/jobs-guest/jobs/api/jobPosting",
            "search_terms": ["desarrollador python"],
            "location": "Buenos Aires",
            "max_pages": 2,
        },
    )
    ingestor = LinkedInGuestIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=_noop_sleep,
    )
    offers = ingestor.fetch()

    assert len(requested_urls) == 1
    parsed = urlsplit(requested_urls[0])
    qs = parse_qs(parsed.query)
    assert qs["keywords"] == ["desarrollador python"]
    assert qs["location"] == ["Buenos Aires"]
    assert qs["start"] == ["0"]

    assert len(offers) == 2
    first = offers[0]
    assert first.external_id == "linkedin-4123456789"
    assert first.title == "Desarrollador Python"
    assert first.company == "Acme Tech"
    assert first.location == "Buenos Aires, Argentina"
    assert first.url == "https://ar.linkedin.com/jobs/view/desarrollador-python-at-acme-4123456789"
    assert first.published_at == datetime(2026, 12, 20, 0, 0, tzinfo=UTC)

    second = offers[1]
    assert second.external_id == "linkedin-4987654321"
    assert second.work_mode == WorkMode.REMOTE

    detail = ingestor.fetch_detail(first.url)
    assert detail is not None
    assert "FastAPI and SQLite experience" in detail
    assert "<" not in detail


def test_linkedin_guest_paginates_when_first_page_has_at_least_20_cards() -> None:
    def _make_page(start_id: int, count: int) -> str:
        cards = [
            (
                f'<div class="base-search-card" data-entity-urn="urn:li:jobPosting:{start_id + i}">'
                f'<a class="base-card__full-link" '
                f'href="https://www.linkedin.com/jobs/view/{start_id + i}"></a>'
                f'<h3 class="base-search-card__title">Role {start_id + i}</h3>'
                f'<h4 class="base-search-card__subtitle">Company {i}</h4>'
                f'<span class="job-search-card__location">Remote</span>'
                f"</div>"
            )
            for i in range(count)
        ]
        return "<html><body>" + "".join(cards) + "</body></html>"

    starts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        qs = parse_qs(urlsplit(str(request.url)).query)
        start = qs.get("start", ["0"])[0]
        starts.append(start)
        if start == "0":
            return httpx.Response(200, text=_make_page(1000, 20))
        return httpx.Response(200, text=_make_page(2000, 3))

    cfg = IngestorConfig(
        id="li-paged",
        type="linkedin_guest",
        enabled=True,
        params={
            "base_url": "https://linkedin.test/search",
            "search_terms": ["python"],
            "max_pages": 2,
        },
    )
    ingestor = LinkedInGuestIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=_noop_sleep,
    )
    offers = ingestor.fetch()

    assert starts == ["0", "25"]
    assert len(offers) == 23


def test_aeok_returns_empty_without_url() -> None:
    cfg = IngestorConfig(id="aeok-empty", type="aeok", enabled=True, params={})
    ingestor = AeokIngestor(cfg, EnvSettings(_env_file=None), sleep_fn=_noop_sleep)
    assert ingestor.fetch() == []


def test_aeok_decodes_latin1_strips_prefix_and_extracts_location() -> None:
    raw_bytes = _read_fixture("aeok_listing.html").encode("latin-1")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=raw_bytes, headers={"content-type": "text/html"})

    cfg = IngestorConfig(
        id="aeok-board",
        type="aeok",
        enabled=True,
        params={"url": "https://board.test/index.php?seccion=empleos", "encoding": "latin-1"},
    )
    ingestor = AeokIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=_noop_sleep,
    )
    offers = ingestor.fetch()

    assert len(offers) == 2
    first = offers[0]
    assert first.title == "Técnico de Mantenimiento Eléctrico"
    assert first.company == "Industrias del Sur SA"
    assert first.location == "Zona Norte, Gran Buenos Aires"
    assert "automatización" in first.description_raw
    assert first.external_id.startswith("aeok-")
    assert first.url.startswith("https://board.test/index.php?seccion=empleos#")

    second = offers[1]
    assert second.title == "Diseñador CAD Junior"
    assert second.location == "Parque Patricios"
    assert second.external_id != first.external_id
