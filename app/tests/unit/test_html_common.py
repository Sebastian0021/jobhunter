from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.backend.ingestors.html_common import (
    build_accept_language,
    build_browser_headers,
    clean_offer_url,
    parse_relative_date,
    polite_delay,
    resolve_ingestor_queries,
    resolve_ingestor_query_location_pairs,
    slugify_search_term,
    strip_html_to_text,
)
from app.shared.contracts import IngestorConfig, TrackProfile


def test_app_codebase_never_imports_or_references_legacy_v1() -> None:
    app_root = Path(__file__).resolve().parents[2]
    this_file = Path(__file__).resolve()
    forbidden_tokens = ("legacy-v1", "legacy_v1", "from scrapers.", "import scrapers.")
    offenders: list[str] = []

    for py_file in sorted(app_root.rglob("*.py")):
        if py_file.resolve() == this_file:
            continue
        content = py_file.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            if token in content:
                offenders.append(f"{py_file.relative_to(app_root)}: contains {token!r}")

    assert offenders == []


def test_headers_and_accept_language_helpers() -> None:
    assert build_accept_language("es-419") == "es-419,es;q=0.9,en;q=0.5"
    assert build_accept_language("en-US") == "en-US,en;q=0.9"
    assert build_accept_language(None) == "en-US,en;q=0.9"

    headers = build_browser_headers("es-AR")
    assert "Mozilla/5.0" in headers["User-Agent"]
    assert "text/html" in headers["Accept"]
    assert headers["Accept-Language"] == "es-AR,es;q=0.9,en;q=0.5"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("hoy", datetime(2026, 12, 28, 0, 0, tzinfo=UTC)),
        ("justo ahora", datetime(2026, 12, 28, 0, 0, tzinfo=UTC)),
        ("ayer", datetime(2026, 12, 27, 0, 0, tzinfo=UTC)),
        ("hace 10 horas", datetime(2026, 12, 28, 0, 0, tzinfo=UTC)),
        ("hace 30 horas", datetime(2026, 12, 27, 0, 0, tzinfo=UTC)),
        ("hace 3 días", datetime(2026, 12, 25, 0, 0, tzinfo=UTC)),
        ("hace 2 semanas", datetime(2026, 12, 14, 0, 0, tzinfo=UTC)),
        ("hace 1 mes", datetime(2026, 11, 28, 0, 0, tzinfo=UTC)),
        ("30+ días", datetime(2026, 11, 28, 0, 0, tzinfo=UTC)),
        ("2 days ago", datetime(2026, 12, 26, 0, 0, tzinfo=UTC)),
        ("2026-12-20", datetime(2026, 12, 20, 0, 0, tzinfo=UTC)),
        ("", None),
        (None, None),
        ("texto sin fecha", None),
    ],
)
def test_parse_relative_date_handles_es_en_and_iso(
    raw: str | None, expected: datetime | None
) -> None:
    reference = datetime(2026, 12, 28, 15, 30, tzinfo=UTC)
    assert parse_relative_date(raw, reference_dt=reference) == expected


def test_slugify_search_term_removes_accents_and_punctuation() -> None:
    assert slugify_search_term("técnico electrónico") == "tecnico-electronico"
    assert slugify_search_term("python / fastapi") == "python-fastapi"
    assert slugify_search_term("  C#   Junior!  ") == "c-junior"


def test_clean_offer_url_resolves_relative_and_filters_query() -> None:
    cleaned = clean_offer_url(
        "https://portal.test",
        "/oferta/123?utm_source=x&jk=abc#frag",
        keep_query_keys=frozenset({"jk"}),
    )
    assert cleaned == "https://portal.test/oferta/123?jk=abc"

    stripped_all = clean_offer_url(
        "https://portal.test",
        "/oferta/123?utm_source=x&jk=abc#frag",
    )
    assert stripped_all == "https://portal.test/oferta/123"
    assert clean_offer_url("https://portal.test", None) is None
    assert clean_offer_url("https://portal.test", "   ") is None


def test_strip_html_to_text_produces_clean_plain_text() -> None:
    html = "<p>Hola<br/><b>mundo</b></p><script>alert(1)</script><p>  Segunda   línea </p>"
    text = strip_html_to_text(html)
    assert "<" not in text
    assert "alert" not in text
    assert text == "Hola\nmundo\nSegunda línea"


def test_polite_delay_uses_injected_sleep_fn_within_bounds() -> None:
    recorded: list[float] = []
    polite_delay(0.5, 1.5, sleep_fn=recorded.append)
    assert len(recorded) == 1
    assert 0.5 <= recorded[0] <= 1.5

    recorded.clear()
    polite_delay(0.0, 0.0, sleep_fn=recorded.append)
    assert recorded == []


def test_resolve_ingestor_queries_combines_params_and_enabled_linked_tracks() -> None:
    config = IngestorConfig(
        id="computrabajo-ar",
        type="computrabajo",
        enabled=True,
        params={"search_terms": ["Python", "Backend Developer"]},
    )
    # Track with explicit search_queries linked to this ingestor
    track_with_queries = SimpleNamespace(
        enabled=True,
        ingestors=["computrabajo-ar"],
        search_queries=["python", "FastAPI"],
        target_roles=["Ignored Role"],
        locations=["Buenos Aires"],
    )
    # Track with empty ingestors (applies to all) and empty search_queries -> fallback target_roles
    track_fallback = TrackProfile(
        track_id="ops-track",
        enabled=True,
        ingestors=[],
        target_roles=["Operations Analyst", "backend developer"],
        locations=["Córdoba"],
    )
    # Disabled track -> must be ignored
    track_disabled = TrackProfile(
        track_id="disabled-track",
        enabled=False,
        ingestors=["computrabajo-ar"],
        target_roles=["Should Not Appear"],
    )
    # Linked to a different ingestor -> must be ignored
    track_other = TrackProfile(
        track_id="other-track",
        enabled=True,
        ingestors=["indeed-ar"],
        target_roles=["Other Ingestor Role"],
    )

    queries = resolve_ingestor_queries(
        config,
        [track_with_queries, track_fallback, track_disabled, track_other],  # type: ignore[list-item]
    )
    assert queries == ["Python", "Backend Developer", "FastAPI", "Operations Analyst"]


def test_resolve_ingestor_query_location_pairs_explicit_and_fallback() -> None:
    explicit_cfg = IngestorConfig(
        id="linkedin-guest",
        type="linkedin_guest",
        enabled=True,
        params={
            "queries": [
                {"keywords": "Python Developer", "location": "Argentina"},
                ["Backend Engineer", None],
            ]
        },
    )
    track = TrackProfile(
        track_id="dev",
        enabled=True,
        target_roles=["Software Engineer"],
        locations=["Buenos Aires"],
    )
    assert resolve_ingestor_query_location_pairs(explicit_cfg, [track]) == [
        ("Python Developer", "Argentina"),
        ("Backend Engineer", None),
    ]

    fallback_cfg = IngestorConfig(
        id="linkedin-guest",
        type="linkedin_guest",
        enabled=True,
        params={"search_terms": ["FastAPI"]},
    )
    assert resolve_ingestor_query_location_pairs(fallback_cfg, [track]) == [
        ("FastAPI", "Buenos Aires"),
        ("Software Engineer", "Buenos Aires"),
    ]

    param_loc_cfg = IngestorConfig(
        id="linkedin-guest",
        type="linkedin_guest",
        enabled=True,
        params={"search_terms": ["FastAPI"], "location": "Remote"},
    )
    assert resolve_ingestor_query_location_pairs(param_loc_cfg, [track]) == [
        ("FastAPI", "Remote"),
        ("Software Engineer", "Remote"),
    ]
