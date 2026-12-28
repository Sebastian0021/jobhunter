from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from app.backend.ingestors import IndeedCffiIngestor, default_registry
from app.backend.ingestors.indeed_ingestor import extract_mosaic_jobcards_json
from app.shared.config import EnvSettings
from app.shared.contracts import IngestorConfig, WorkMode

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "html"


def _read_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def _noop_sleep(_seconds: float) -> None:
    return None


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


def test_default_registry_includes_indeed_cffi() -> None:
    assert "indeed_cffi" in default_registry().known_types()


def test_indeed_returns_empty_without_base_url() -> None:
    called = False

    def fake_get(*_args: Any, **_kwargs: Any) -> _FakeResponse:
        nonlocal called
        called = True
        return _FakeResponse("")

    cfg = IngestorConfig(
        id="indeed-empty",
        type="indeed_cffi",
        enabled=True,
        params={"search_terms": ["python"]},
    )
    ingestor = IndeedCffiIngestor(
        cfg,
        EnvSettings(_env_file=None),
        http_get=fake_get,
        sleep_fn=_noop_sleep,
    )
    assert ingestor.fetch() == []
    assert not called


def test_indeed_encodes_query_and_location_filters_stubs_and_enriches_from_json() -> None:
    listing_html = _read_fixture("indeed_listing.html")
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_get(url: str, **kwargs: Any) -> _FakeResponse:
        calls.append((url, kwargs))
        return _FakeResponse(listing_html)

    cfg = IngestorConfig(
        id="indeed-ar",
        type="indeed_cffi",
        enabled=True,
        params={
            "base_url": "https://indeed.test/",
            "search_terms": ["técnico python"],
            "location": "Buenos Aires",
            "max_pages": 3,
            "impersonate": "chrome",
        },
    )
    ingestor = IndeedCffiIngestor(
        cfg,
        EnvSettings(_env_file=None),
        http_get=fake_get,
        sleep_fn=_noop_sleep,
    )
    offers = ingestor.fetch()

    # Stops early after page 1 because fixture has < 10 cards
    assert len(calls) == 1
    requested_url, kwargs = calls[0]
    parsed = urlsplit(requested_url)
    qs = parse_qs(parsed.query)
    assert parsed.path == "/jobs"
    assert qs["q"] == ["técnico python"]
    assert qs["l"] == ["Buenos Aires"]
    assert qs["start"] == ["0"]
    assert kwargs["impersonate"] == "chrome"

    # Only the 2 valid 16-char hex jks survive (890abcdef and invalid stub ignored)
    assert len(offers) == 2

    first = offers[0]
    assert first.external_id == "0123456789abcdef"
    assert first.url == "https://indeed.test/viewjob?jk=0123456789abcdef"
    assert first.title == "Técnico Python"
    assert first.company == "Andes Systems"
    assert first.location == "Buenos Aires, Buenos Aires"
    assert "$ 2.000.000 por mes" in first.description_raw
    assert "Automatización con Python y SQL." in first.description_raw
    assert first.published_at == datetime.fromtimestamp(1798070400000 / 1000, tz=UTC)

    second = offers[1]
    assert second.external_id == "fedcba9876543210"
    assert second.company == "Pampa Labs DOM"
    assert second.work_mode == WorkMode.REMOTE
    assert second.published_at is not None
    assert second.published_at.date() == datetime.now(UTC).date() - timedelta(days=2)


def test_indeed_json_state_does_not_leak_between_instances() -> None:
    rich_html = _read_fixture("indeed_listing.html")
    plain_html = """
    <html><body>
      <div class="cardOutline tapItem">
        <h2 class="jobTitle">
          <a data-jk="0123456789abcdef" href="/rc/clk?jk=0123456789abcdef">
            <span>Plain Role</span>
          </a>
        </h2>
      </div>
    </body></html>
    """
    cfg = IngestorConfig(
        id="indeed-iso",
        type="indeed_cffi",
        enabled=True,
        params={"base_url": "https://indeed.test", "search_terms": ["python"]},
    )
    first_ingestor = IndeedCffiIngestor(
        cfg,
        EnvSettings(_env_file=None),
        http_get=lambda _u, **_kw: _FakeResponse(rich_html),
        sleep_fn=_noop_sleep,
    )
    first_offers = first_ingestor.fetch()
    assert first_offers[0].company == "Andes Systems"

    second_ingestor = IndeedCffiIngestor(
        cfg,
        EnvSettings(_env_file=None),
        http_get=lambda _u, **_kw: _FakeResponse(plain_html),
        sleep_fn=_noop_sleep,
    )
    second_offers = second_ingestor.fetch()
    assert len(second_offers) == 1
    assert second_offers[0].company == "Unknown"
    assert second_offers[0].published_at is None


def test_extract_mosaic_jobcards_json_handles_nested_braces_and_strings() -> None:
    html = (
        '<script>window.mosaic.providerData["mosaic-provider-jobcards"]='
        '{"metaData":{"note":"curly } brace \\"quoted\\"","results":[]}};'
        "window.other={};</script>"
    )
    parsed = extract_mosaic_jobcards_json(html)
    assert parsed is not None
    assert parsed["metaData"]["note"] == 'curly } brace "quoted"'
    assert extract_mosaic_jobcards_json("<html></html>") is None
    assert (
        extract_mosaic_jobcards_json(
            'window.mosaic.providerData["mosaic-provider-jobcards"]={"broken":'
        )
        is None
    )


def test_indeed_stops_pagination_without_next_button() -> None:
    def _make_ten_cards(with_next: bool) -> str:
        cards = [
            (
                '<div class="cardOutline tapItem">'
                f'<h2 class="jobTitle"><a data-jk="{i:016x}" href="/viewjob?jk={i:016x}">'
                f"<span>Job {i}</span></a></h2></div>"
            )
            for i in range(1, 11)
        ]
        nav = (
            '<nav aria-label="pagination"><a aria-label="Next Page">Next</a></nav>'
            if with_next
            else '<nav aria-label="pagination"><span>Last page</span></nav>'
        )
        return "<html><body>" + "".join(cards) + nav + "</body></html>"

    starts: list[str] = []

    def fake_get(url: str, **_kwargs: Any) -> _FakeResponse:
        start = parse_qs(urlsplit(url).query).get("start", ["0"])[0]
        starts.append(start)
        return _FakeResponse(_make_ten_cards(with_next=(start == "0")))

    cfg = IngestorConfig(
        id="indeed-pages",
        type="indeed_cffi",
        enabled=True,
        params={"base_url": "https://indeed.test", "search_terms": ["python"], "max_pages": 3},
    )
    ingestor = IndeedCffiIngestor(
        cfg,
        EnvSettings(_env_file=None),
        http_get=fake_get,
        sleep_fn=_noop_sleep,
    )
    offers = ingestor.fetch()

    assert starts == ["0", "10"]
    assert len(offers) == 10


def test_indeed_fetch_detail_extracts_job_description_text() -> None:
    detail_html = _read_fixture("indeed_detail.html")
    calls: list[dict[str, Any]] = []

    def fake_get(url: str, **kwargs: Any) -> _FakeResponse:
        calls.append({"url": url, **kwargs})
        return _FakeResponse(detail_html)

    cfg = IngestorConfig(
        id="indeed-detail",
        type="indeed_cffi",
        enabled=True,
        params={"base_url": "https://indeed.test", "impersonate": "chrome"},
    )
    ingestor = IndeedCffiIngestor(
        cfg,
        EnvSettings(_env_file=None),
        http_get=fake_get,
        sleep_fn=_noop_sleep,
    )
    detail = ingestor.fetch_detail("https://indeed.test/viewjob?jk=0123456789abcdef")

    assert detail is not None
    assert "Técnico Python" in detail
    assert "FastAPI y SQLite" in detail
    assert "<" not in detail
    assert calls[0]["impersonate"] == "chrome"


def test_indeed_continues_next_query_after_http_error() -> None:
    listing_html = _read_fixture("indeed_listing.html")

    def fake_get(url: str, **_kwargs: Any) -> _FakeResponse:
        q = parse_qs(urlsplit(url).query).get("q", [""])[0]
        if q == "failing":
            raise RuntimeError("403 forbidden")
        return _FakeResponse(listing_html)

    cfg = IngestorConfig(
        id="indeed-err",
        type="indeed_cffi",
        enabled=True,
        params={
            "base_url": "https://indeed.test",
            "search_terms": ["failing", "python"],
            "max_pages": 1,
        },
    )
    ingestor = IndeedCffiIngestor(
        cfg,
        EnvSettings(_env_file=None),
        http_get=fake_get,
        sleep_fn=_noop_sleep,
    )
    offers = ingestor.fetch()
    assert len(offers) == 2
