from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import yaml
from pydantic import ValidationError

from app.backend.ingestors import AeokIngestor, LinkedInGuestIngestor
from app.backend.ingestors.base import compute_dedup_hash
from app.backend.prefilter import (
    evaluate_offer_for_track,
    extract_required_experience_years,
)
from app.shared.config import EnvSettings
from app.shared.contracts import (
    AppYamlConfig,
    IngestorConfig,
    JobOffer,
    LexicalScoringConfig,
    TrackProfile,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def _noop_sleep(_seconds: float) -> None:
    return None


def _make_offer(
    *,
    source_id: str = "linkedin-guest",
    external_id: str = "1",
    title: str = "Backend Developer",
    company: str = "Acme",
    description: str = "Python FastAPI",
    published_at: datetime | None = None,
) -> JobOffer:
    url = f"https://jobs.test/{source_id}/{external_id}"
    return JobOffer(
        source_id=source_id,
        external_id=external_id,
        dedup_hash=compute_dedup_hash(source_id, title, company, url),
        title=title,
        company=company,
        url=url,
        description_raw=description,
        published_at=published_at,
    )


def test_linkedin_guest_discards_company_and_non_numeric_cards_and_sends_f_tpr() -> None:
    listing_html = """<!doctype html>
    <html><body>
      <div class="base-search-card" data-entity-urn="urn:li:company:99999">
        <a class="base-card__full-link" href="https://www.linkedin.com/company/acme/jobs/"></a>
        <h3 class="base-search-card__title">Ver empleos en Acme</h3>
        <h4 class="base-search-card__subtitle">Acme</h4>
      </div>
      <div class="base-search-card" data-entity-urn="urn:li:jobPosting:1111111111">
        <a class="base-card__full-link" href="https://www.linkedin.com/company/acme/jobs/?trk=1"></a>
        <h3 class="base-search-card__title">Company Link With URN</h3>
        <h4 class="base-search-card__subtitle">Acme</h4>
      </div>
      <div class="base-search-card">
        <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/backend-dev-sin-id"></a>
        <h3 class="base-search-card__title">Sin ID Numerico</h3>
        <h4 class="base-search-card__subtitle">NoId Corp</h4>
      </div>
      <div class="base-search-card">
        <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/backend-dev-1234567890?trk=foo"></a>
        <h3 class="base-search-card__title">Backend Developer</h3>
        <h4 class="base-search-card__subtitle">Real Tech</h4>
        <span class="job-search-card__location">Buenos Aires</span>
        <time datetime="2026-12-26">2 days ago</time>
      </div>
    </body></html>
    """
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(200, text=listing_html)

    cfg = IngestorConfig(
        id="li-guest",
        type="linkedin_guest",
        enabled=True,
        params={
            "base_url": "https://linkedin.test/jobs-guest/jobs/api/seeMoreJobPostings/search",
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
                track_id="backend-track",
                enabled=True,
                ingestors=["li-guest"],
                search_queries=["python developer"],
                locations=["Buenos Aires"],
                lexical_scoring=LexicalScoringConfig(max_active_days=14),
            )
        ]
    )

    offers = ingestor.fetch()

    assert len(requested_urls) == 2
    parsed_qs = [parse_qs(urlsplit(url).query) for url in requested_urls]
    assert [qs.get("location") for qs in parsed_qs] == [
        ["Buenos Aires, Argentina"],
        ["Greater Buenos Aires, Argentina"],
    ]
    assert all(qs.get("f_TPR") == ["r1209600"] for qs in parsed_qs)

    assert len(offers) == 1
    assert offers[0].external_id == "linkedin-1234567890"
    assert offers[0].url == "https://www.linkedin.com/jobs/view/backend-dev-1234567890"
    assert offers[0].title == "Backend Developer"


def test_linkedin_guest_params_max_age_days_overrides_tracks_f_tpr() -> None:
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(200, text="<html><body></body></html>")

    cfg = IngestorConfig(
        id="li-age",
        type="linkedin_guest",
        enabled=True,
        params={
            "base_url": "https://linkedin.test/search",
            "search_terms": ["python"],
            "max_age_days": 7,
            "max_pages": 1,
        },
    )
    ingestor = LinkedInGuestIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=_noop_sleep,
    )
    ingestor.fetch()

    assert len(requested_urls) == 1
    qs = parse_qs(urlsplit(requested_urls[0]).query)
    assert qs.get("f_TPR") == ["r604800"]


def test_linkedin_guest_fetch_detail_falls_back_to_json_ld_and_rejects_company_urls() -> None:
    called_urls: list[str] = []
    json_ld_detail_html = """<!doctype html>
    <html>
      <head>
        <script type="application/ld+json">
          {
            "@context": "https://schema.org",
            "@type": "JobPosting",
            "title": "Backend Engineer",
            "description": "<p>Buscamos dev Python con FastAPI.</p><ul><li>SQLite WAL</li></ul>"
          }
        </script>
      </head>
      <body><div>No standard markup div here</div></body>
    </html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        called_urls.append(str(request.url))
        return httpx.Response(200, text=json_ld_detail_html)

    cfg = IngestorConfig(
        id="li-detail",
        type="linkedin_guest",
        enabled=True,
        params={"detail_base_url": "https://linkedin.test/jobs-guest/jobs/api/jobPosting"},
    )
    ingestor = LinkedInGuestIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=_noop_sleep,
    )

    assert ingestor.fetch_detail("https://www.linkedin.com/company/acme/jobs/") is None
    assert called_urls == []

    detail = ingestor.fetch_detail("https://www.linkedin.com/jobs/view/backend-engineer-1234567890")
    assert detail is not None
    assert "Buscamos dev Python con FastAPI." in detail
    assert "SQLite WAL" in detail
    assert "<" not in detail


def test_aeok_extracts_contact_email_into_raw_payload() -> None:
    html = """<!doctype html>
    <html><body>
      <table width="560">
        <tr>
          <td bgcolor="#CCCCCC" colspan="2"><strong>Se Buscan: Técnico de Soporte</strong></td>
        </tr>
        <tr>
          <td colspan="2">
            Sistemas Globales SRL
            Buscamos técnico para mantenimiento de servidores Linux y redes corporativas.
            Enviar CV actualizado a RRHH@SistemasGlobales.com.ar indicando remuneración.
          </td>
        </tr>
      </table>
      <table width="560">
        <tr><td bgcolor="#CCCCCC" colspan="2"><strong>Analista de Redes</strong></td></tr>
        <tr>
          <td colspan="2">
            Conectividad Sur SA
            Administración de switches y firewalls con experiencia en fibra óptica.
            Postularse vía <a href="mailto:seleccion@conectividadsur.com?subject=CV">correo</a>.
          </td>
        </tr>
      </table>
    </body></html>
    """

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=html.encode("latin-1"))

    cfg = IngestorConfig(
        id="aeok-email",
        type="aeok",
        enabled=True,
        params={"url": "https://board.test/empleos", "encoding": "latin-1"},
    )
    ingestor = AeokIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=_noop_sleep,
    )
    offers = ingestor.fetch()

    assert len(offers) == 2
    assert offers[0].raw_payload.get("contact_email") == "rrhh@sistemasglobales.com.ar"
    assert offers[1].raw_payload.get("contact_email") == "seleccion@conectividadsur.com"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Se requieren 3+ años de experiencia en backend", 3),
        ("We need 5 years of experience with Python and AWS", 5),
        ("Mínimo 2 años comprobables en diseño gráfico", 2),
        ("Al menos 4 años trabajando en soporte técnico", 4),
        ("Experiencia mínima de 3 años en SQL", 3),
        ("Requisitos: 2 a 4 años de experiencia en desarrollo web", 2),
        ("At least 6 years of experience in cloud architecture", 6),
        ("Empresa fundada en 2024 con crecimiento acelerado", None),
        ("Sumate a un equipo de 15 personas multidisciplinario", None),
        ("Proyectos activos desde 2026 en toda la región", None),
        ("Compañía líder con 25 años en el mercado industrial", None),
        ("Requisito: mayor de 18 años con secundario completo", None),
        ("Experiencia en Python 3 y Docker", None),
        ("Historial 2024 años de experiencia", None),
    ],
)
def test_extract_required_experience_years_and_false_positive_guards(
    text: str,
    expected: int | None,
) -> None:
    assert extract_required_experience_years(text) == expected


def test_evaluate_offer_experience_years_discard_penalize_and_source_toggle() -> None:
    offer_5y = _make_offer(
        source_id="linkedin-guest",
        description="Python FastAPI. Se requieren 5 años de experiencia comprobable.",
    )
    offer_2y = _make_offer(
        source_id="linkedin-guest",
        description="Python FastAPI. Mínimo 2 años de experiencia.",
    )

    discard_track = TrackProfile(
        track_id="junior-backend",
        enabled=True,
        experience_level="junior",
        is_default=True,
        cv_enabled=True,
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 10.0, "fastapi": 5.0},
            max_years_experience=2,
            experience_years_mode="discard",
            max_freshness_score=0.0,
        ),
    )

    res_5y = evaluate_offer_for_track(offer_5y, discard_track)
    assert res_5y.passed is False
    assert res_5y.reason == "experience_years_exceeded"

    res_2y = evaluate_offer_for_track(offer_2y, discard_track)
    assert res_2y.passed is True
    assert res_2y.lexical_score == 15.0

    penalize_track = TrackProfile(
        track_id="junior-penalize",
        enabled=True,
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 10.0, "fastapi": 5.0},
            max_years_experience=2,
            experience_years_mode="penalize",
            experience_years_penalty=-6.0,
            max_freshness_score=0.0,
        ),
    )
    res_penalized = evaluate_offer_for_track(offer_5y, penalize_track)
    assert res_penalized.passed is True
    assert res_penalized.lexical_score == 9.0
    assert any(
        hit.category == "penalty" and hit.weight == -6.0
        for hit in res_penalized.breakdown.matched_terms
    )

    source_toggle_track = TrackProfile(
        track_id="source-toggle",
        enabled=True,
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 10.0},
            max_years_experience=2,
            experience_years_mode="discard",
            apply_experience_filter_by_source={"aeok": False},
            max_freshness_score=0.0,
        ),
    )
    aeok_offer_5y = _make_offer(
        source_id="aeok",
        description="Python. Se requieren 5 años de experiencia.",
    )
    assert evaluate_offer_for_track(aeok_offer_5y, source_toggle_track).passed is True
    assert evaluate_offer_for_track(offer_5y, source_toggle_track).passed is False


def test_evaluate_offer_enforces_max_active_days_by_published_at() -> None:
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    track = TrackProfile(
        track_id="ttl-track",
        enabled=True,
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 10.0},
            max_active_days=14,
            enforce_max_active_days=True,
            max_freshness_score=0.0,
        ),
    )

    expired_offer = _make_offer(
        description="Python backend",
        published_at=now - timedelta(days=20),
    )
    res_expired = evaluate_offer_for_track(expired_offer, track, now_utc=now)
    assert res_expired.passed is False
    assert res_expired.reason == "expired_publication"

    fresh_offer = _make_offer(
        description="Python backend",
        published_at=now - timedelta(days=10),
    )
    assert evaluate_offer_for_track(fresh_offer, track, now_utc=now).passed is True

    undated_offer = _make_offer(description="Python backend", published_at=None)
    assert evaluate_offer_for_track(undated_offer, track, now_utc=now).passed is True


def test_track_profile_validates_experience_level_and_config_example_excludes_imap_eml() -> None:
    with pytest.raises(ValidationError):
        TrackProfile(track_id="bad-level", experience_level="staff")  # type: ignore[arg-type]

    config_path = REPO_ROOT / "app" / "examples" / "config.yaml.example"
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    cfg = AppYamlConfig.model_validate(raw)
    assert all(ing.type != "imap_eml" for ing in cfg.ingestors)
