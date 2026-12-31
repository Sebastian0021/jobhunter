from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from app.backend.api.main import create_app
from app.backend.ingestors import (
    ComputrabajoIngestor,
    IndeedCffiIngestor,
    LinkedInGuestIngestor,
)
from app.backend.ingestors.base import compute_dedup_hash
from app.backend.ingestors.html_common import resolve_portal_query_locations
from app.backend.prefilter import evaluate_offer_for_track
from app.hermes.profiles import (
    save_app_config_yaml,
    save_master_facts_yaml,
    save_track_profile_yaml,
    save_user_profile_yaml,
)
from app.shared.config import EnvSettings, load_master_facts
from app.shared.contracts import (
    AppYamlConfig,
    HermesConfig,
    IngestorConfig,
    JobOffer,
    LexicalScoringConfig,
    TrackProfile,
    UserProfile,
    WorkMode,
)
from app.shared.locations import (
    expand_location_match_terms,
    has_remote_location_preset,
    list_location_presets,
    resolve_location_preset,
    translate_locations_for_portal,
)

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


def _noop_sleep(_seconds: float) -> None:
    return None


def _make_offer(
    *,
    location: str | None = None,
    work_mode: WorkMode | None = None,
    description: str = "Python FastAPI developer",
    title: str = "Backend Developer",
) -> JobOffer:
    url = f"https://jobs.test/offer/{abs(hash((title, location, description)))}"
    return JobOffer(
        source_id="linkedin-guest",
        external_id="loc-1",
        dedup_hash=compute_dedup_hash("linkedin-guest", title, "Acme", url),
        title=title,
        company="Acme",
        url=url,
        location=location,
        work_mode=work_mode,
        description_raw=description,
    )


class _FakeIndeedResponse:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


def test_location_presets_catalog_and_resolution_precedence() -> None:
    presets = list_location_presets()
    assert [preset.id for preset in presets] == [
        "buenos-aires-amba",
        "caba",
        "gba",
        "remoto-argentina",
    ]
    assert all(preset.description.strip() for preset in presets)

    # Exact IDs and labels
    assert resolve_location_preset("buenos-aires-amba") is not None
    assert resolve_location_preset("buenos-aires-amba").id == "buenos-aires-amba"  # type: ignore[union-attr]
    assert resolve_location_preset("Buenos Aires (CABA + GBA)").id == "buenos-aires-amba"  # type: ignore[union-attr]
    assert resolve_location_preset("Solo CABA (Capital Federal)").id == "caba"  # type: ignore[union-attr]
    assert resolve_location_preset("Solo GBA (Gran Buenos Aires)").id == "gba"  # type: ignore[union-attr]
    assert resolve_location_preset("Remoto desde Argentina").id == "remoto-argentina"  # type: ignore[union-attr]

    # Specific presets win over broad buenos-aires-amba
    assert resolve_location_preset("CABA").id == "caba"  # type: ignore[union-attr]
    assert resolve_location_preset("Capital Federal").id == "caba"  # type: ignore[union-attr]
    assert resolve_location_preset("Autonomous City of Buenos Aires").id == "caba"  # type: ignore[union-attr]
    assert resolve_location_preset("Ciudad Autónoma de Buenos Aires").id == "caba"  # type: ignore[union-attr]

    assert resolve_location_preset("GBA").id == "gba"  # type: ignore[union-attr]
    assert resolve_location_preset("Gran Buenos Aires").id == "gba"  # type: ignore[union-attr]
    assert resolve_location_preset("Zona Norte").id == "gba"  # type: ignore[union-attr]

    # Broad AMBA / legacy Buenos Aires
    assert resolve_location_preset("Buenos Aires").id == "buenos-aires-amba"  # type: ignore[union-attr]
    assert resolve_location_preset("AMBA").id == "buenos-aires-amba"  # type: ignore[union-attr]

    # Remote preset
    remote = resolve_location_preset("Remoto")
    assert remote is not None
    assert remote.id == "remoto-argentina"
    assert remote.is_remote is True

    # Unknown free text returns None
    assert resolve_location_preset("Córdoba") is None
    assert resolve_location_preset("   ") is None


def test_expand_terms_remote_detection_and_portal_translation() -> None:
    expanded = expand_location_match_terms(["Buenos Aires", "Córdoba"])
    assert "caba" in expanded
    assert "capital federal" in expanded
    assert "autonomous city of buenos aires" in expanded
    assert "gran buenos aires" in expanded
    assert "cordoba" in expanded
    assert len(expanded) == len(set(expanded))

    assert has_remote_location_preset(["remoto-argentina"]) is True
    assert has_remote_location_preset(["Remoto desde Argentina"]) is True
    assert has_remote_location_preset(["caba", "Córdoba"]) is False

    assert translate_locations_for_portal(["buenos-aires-amba"], "computrabajo") == [
        "capital-federal",
        "buenos-aires-gba",
    ]
    assert translate_locations_for_portal(["buenos-aires-amba"], "indeed_cffi") == ["Buenos Aires"]
    assert translate_locations_for_portal(["buenos-aires-amba"], "linkedin_guest") == [
        "Buenos Aires, Argentina",
        "Greater Buenos Aires, Argentina",
    ]

    assert translate_locations_for_portal(["remoto-argentina"], "computrabajo") == [""]
    assert translate_locations_for_portal(["remoto-argentina"], "indeed_cffi") == ["Remoto"]
    assert translate_locations_for_portal(["remoto-argentina"], "linkedin_guest") == ["Argentina"]

    # Free text preserved (and slugified for Computrabajo)
    assert translate_locations_for_portal(["Córdoba"], "computrabajo") == ["cordoba"]
    assert translate_locations_for_portal(["Córdoba"], "indeed_cffi") == ["Córdoba"]
    assert translate_locations_for_portal(["Córdoba"], "linkedin_guest") == ["Córdoba"]


@pytest.mark.parametrize(
    "offer_location",
    [
        "Capital Federal",
        "CABA, Argentina",
        "Autonomous City of Buenos Aires",
        "Gran Buenos Aires",
        "Buenos Aires-GBA",
    ],
)
def test_prefilter_expands_buenos_aires_synonyms(offer_location: str) -> None:
    track = TrackProfile(
        track_id="amba-track",
        enabled=True,
        locations=["Buenos Aires"],
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 5.0},
            enforce_locations=True,
            max_freshness_score=0.0,
        ),
    )
    offer = _make_offer(location=offer_location, description="Python backend presencial")
    result = evaluate_offer_for_track(offer, track)
    assert result.passed is True
    assert result.breakdown.location_bonus == 1.0


def test_prefilter_caba_preset_does_not_match_gba_and_remote_preset_matches_remote() -> None:
    caba_track = TrackProfile(
        track_id="caba-only",
        enabled=True,
        locations=["caba"],
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 5.0},
            enforce_locations=True,
            max_freshness_score=0.0,
        ),
    )
    assert evaluate_offer_for_track(_make_offer(location="Capital Federal"), caba_track).passed
    gba_res = evaluate_offer_for_track(
        _make_offer(location="Zona Norte, Gran Buenos Aires", description="Python presencial"),
        caba_track,
    )
    assert gba_res.passed is False
    assert gba_res.reason == "location_mismatch"

    remote_track = TrackProfile(
        track_id="remote-ar",
        enabled=True,
        locations=["remoto-argentina"],
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 5.0},
            enforce_locations=True,
            max_freshness_score=0.0,
        ),
    )
    telework_offer = _make_offer(
        location="Argentina",
        description="Python con modalidad teletrabajo",
    )
    telework_res = evaluate_offer_for_track(telework_offer, remote_track)
    assert telework_res.passed is True
    assert telework_res.breakdown.location_bonus == 1.0

    latam_text_offer = _make_offer(
        location=None,
        description="Python developer work from home LATAM",
    )
    latam_res = evaluate_offer_for_track(latam_text_offer, remote_track)
    assert latam_res.passed is True
    assert latam_res.breakdown.location_bonus == 1.0

    onsite_foreign = _make_offer(
        location="Madrid, España",
        description="Python presencial en oficina",
    )
    foreign_res = evaluate_offer_for_track(onsite_foreign, remote_track)
    assert foreign_res.passed is False
    assert foreign_res.reason == "location_mismatch"


def test_computrabajo_translates_presets_free_text_and_fallback() -> None:
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(200, text="<html><body></body></html>")

    cfg = IngestorConfig(
        id="ct-ar",
        type="computrabajo",
        enabled=True,
        params={
            "base_url": "https://ct.test",
            "location_slug": "Mendoza",
            "max_pages": 1,
        },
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
                track_id="amba",
                enabled=True,
                ingestors=["ct-ar"],
                search_queries=["python dev"],
                locations=["buenos-aires-amba"],
            ),
            TrackProfile(
                track_id="remote",
                enabled=True,
                ingestors=["ct-ar"],
                search_queries=["fastapi"],
                locations=["remoto-argentina"],
            ),
            TrackProfile(
                track_id="free-loc",
                enabled=True,
                ingestors=["ct-ar"],
                search_queries=["qa analyst"],
                locations=["Córdoba"],
            ),
            TrackProfile(
                track_id="fallback-loc",
                enabled=True,
                ingestors=["ct-ar"],
                search_queries=["soporte"],
                locations=[],
            ),
        ]
    )

    ingestor.fetch()

    assert requested_urls == [
        "https://ct.test/trabajo-de-python-dev-en-capital-federal?pagina=1",
        "https://ct.test/trabajo-de-python-dev-en-buenos-aires-gba?pagina=1",
        "https://ct.test/trabajo-de-fastapi?pagina=1",
        "https://ct.test/trabajo-de-qa-analyst-en-cordoba?pagina=1",
        "https://ct.test/trabajo-de-soporte-en-mendoza?pagina=1",
    ]


def test_indeed_translates_presets_free_text_and_fallback() -> None:
    requested: list[tuple[str, str | None]] = []

    def fake_get(url: str, **_kwargs: Any) -> _FakeIndeedResponse:
        qs = parse_qs(urlsplit(url).query)
        q = qs.get("q", [""])[0]
        loc = qs.get("l", [None])[0]
        requested.append((q, loc))
        return _FakeIndeedResponse("<html><body></body></html>")

    cfg = IngestorConfig(
        id="indeed-ar",
        type="indeed_cffi",
        enabled=True,
        params={
            "base_url": "https://indeed.test",
            "location": "Rosario",
            "max_pages": 1,
        },
    )
    ingestor = IndeedCffiIngestor(
        cfg,
        EnvSettings(_env_file=None),
        http_get=fake_get,
        sleep_fn=_noop_sleep,
    )
    ingestor.set_active_tracks(
        [
            TrackProfile(
                track_id="t1",
                enabled=True,
                ingestors=["indeed-ar"],
                search_queries=["python"],
                locations=["caba", "remoto-argentina"],
            ),
            TrackProfile(
                track_id="t2",
                enabled=True,
                ingestors=["indeed-ar"],
                search_queries=["data"],
                locations=["Córdoba"],
            ),
            TrackProfile(
                track_id="t3",
                enabled=True,
                ingestors=["indeed-ar"],
                search_queries=["helpdesk"],
                locations=[],
            ),
        ]
    )

    ingestor.fetch()

    assert requested == [
        ("python", "Capital Federal, Buenos Aires"),
        ("python", "Remoto"),
        ("data", "Córdoba"),
        ("helpdesk", "Rosario"),
    ]


def test_linkedin_translates_presets_free_text_and_fallback() -> None:
    requested: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        qs = parse_qs(urlsplit(str(request.url)).query)
        requested.append((qs.get("keywords", [""])[0], qs.get("location", [None])[0]))
        return httpx.Response(200, text="<html><body></body></html>")

    cfg = IngestorConfig(
        id="li-ar",
        type="linkedin_guest",
        enabled=True,
        params={
            "base_url": "https://linkedin.test/search",
            "location": "Mendoza",
            "max_pages": 1,
        },
    )
    ingestor = LinkedInGuestIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=_noop_sleep,
    )
    ingestor.set_active_tracks(
        [
            TrackProfile(
                track_id="t1",
                enabled=True,
                ingestors=["li-ar"],
                search_queries=["python"],
                locations=["buenos-aires-amba"],
            ),
            TrackProfile(
                track_id="t2",
                enabled=True,
                ingestors=["li-ar"],
                search_queries=["devops"],
                locations=["remoto-argentina", "Córdoba"],
            ),
            TrackProfile(
                track_id="t3",
                enabled=True,
                ingestors=["li-ar"],
                search_queries=["qa"],
                locations=[],
            ),
        ]
    )

    ingestor.fetch()

    assert requested == [
        ("python", "Buenos Aires, Argentina"),
        ("python", "Greater Buenos Aires, Argentina"),
        ("devops", "Argentina"),
        ("devops", "Córdoba"),
        ("qa", "Mendoza"),
    ]

    # Explicit queries param takes precedence on linkedin_guest
    explicit_cfg = IngestorConfig(
        id="li-explicit",
        type="linkedin_guest",
        enabled=True,
        params={
            "queries": [
                {"keywords": "SRE", "location": "Argentina"},
                ["ML Engineer", None],
            ]
        },
    )
    assert resolve_portal_query_locations(
        explicit_cfg,
        [],
        portal="linkedin_guest",
        fallback_param_key="location",
    ) == [("SRE", "Argentina"), ("ML Engineer", None)]


def test_user_track_scoring_api_exposes_location_presets(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    users_dir = data_dir / "users"
    config_path = data_dir / "config.yaml"
    db_path = data_dir / "jobs.sqlite"
    user_dir = users_dir / "ana"
    tracks_dir = user_dir / "tracks"

    cfg = AppYamlConfig(
        app={
            "timezone": "UTC",
            "default_currency": "USD",
            "default_locale": "es",
            "data_dir": str(data_dir),
        },
        hermes=HermesConfig(provider="mock"),
        ingestors=[],
    )
    save_app_config_yaml(cfg.model_dump(mode="json"), config_path)
    save_user_profile_yaml(
        UserProfile(user_id="ana", display_name="Ana").model_dump(mode="json"),
        users_dir,
        db_path=db_path,
    )
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    save_master_facts_yaml(facts.model_dump(mode="json"), user_dir / "master_facts.yaml")
    save_track_profile_yaml(
        TrackProfile(
            track_id="backend",
            display_name="Backend",
            enabled=True,
            locations=["buenos-aires-amba"],
        ).model_dump(mode="json"),
        tracks_dir,
        db_path=db_path,
        user_id="ana",
    )

    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=config_path,
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="mock",
    )
    client = TestClient(create_app(env=env))

    res = client.get("/api/users/ana/tracks/backend/scoring")
    assert res.status_code == 200
    body = res.json()
    presets = body["location_presets"]
    assert [p["id"] for p in presets] == [
        "buenos-aires-amba",
        "caba",
        "gba",
        "remoto-argentina",
    ]
    amba = presets[0]
    assert amba["label"] == "Buenos Aires (CABA + GBA)"
    assert amba["is_remote"] is False
    assert amba["portal_preview"]["computrabajo"] == ["capital-federal", "buenos-aires-gba"]
    assert amba["portal_preview"]["indeed_cffi"] == ["Buenos Aires"]
    assert amba["portal_preview"]["linkedin_guest"] == [
        "Buenos Aires, Argentina",
        "Greater Buenos Aires, Argentina",
    ]
    remote = presets[3]
    assert remote["is_remote"] is True
    assert remote["portal_preview"]["computrabajo"] == [""]
