from email.message import EmailMessage
from typing import Any

import httpx
import pytest

from app.backend.ingestors import (
    ApifyIngestor,
    BaseIngestor,
    ImapEmlIngestor,
    JobSpyIngestor,
    JsonApiIngestor,
    compute_dedup_hash,
    default_registry,
    normalize_work_mode,
    parse_eml_message,
)
from app.shared.config import EnvSettings
from app.shared.contracts import AppYamlConfig, IngestorConfig, JobOffer, TrackProfile, WorkMode


def test_dedup_hash_ignores_tracking_params_and_whitespace() -> None:
    h1 = compute_dedup_hash(
        "src",
        "Backend Engineer",
        "Acme Corp",
        "https://example.org/jobs/123?utm_source=email&refId=abc",
    )
    h2 = compute_dedup_hash(
        "src",
        "  backend   engineer ",
        "acme corp",
        "https://EXAMPLE.ORG/jobs/123/",
    )
    assert h1 == h2


def test_registry_builds_only_enabled_ingestors_from_config() -> None:
    cfg = AppYamlConfig(
        ingestors=[
            IngestorConfig(id="api-1", type="json_api", enabled=True),
            IngestorConfig(id="apify-1", type="apify", enabled=False),
            IngestorConfig(id="imap-1", type="imap_eml", enabled=True),
        ]
    )
    env = EnvSettings(_env_file=None)
    registry = default_registry()
    built = registry.build_enabled(cfg, env)
    assert [i.ingestor_id for i in built] == ["api-1", "imap-1"]

    with pytest.raises(ValueError, match="Unknown ingestor type"):
        registry.build(IngestorConfig(id="bad", type="custom_scraper", enabled=True), env)


def test_json_api_ingestor_parses_getonboard_jsonapi_payload() -> None:
    sample_response = {
        "data": [
            {
                "id": "gob-99",
                "attributes": {
                    "title": "Python Backend Developer",
                    "description": "Build FastAPI services",
                    "remote": True,
                    "min_salary": 3500,
                    "max_salary": 4500,
                    "currency": "USD",
                    "countries": ["Remote"],
                    "company": {"data": {"attributes": {"name": "CloudWorks"}}},
                },
                "links": {"public_url": "https://www.getonbrd.com/jobs/python-backend-99"},
            }
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert "/api/v0/categories/programming/jobs" in str(request.url)
        return httpx.Response(200, json=sample_response)

    cfg = IngestorConfig(
        id="gob-json",
        type="json_api",
        enabled=True,
        params={"base_url": "https://www.getonbrd.com", "categories": ["programming"]},
    )
    ingestor = JsonApiIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
    )
    offers = ingestor.fetch()

    assert len(offers) == 1
    assert offers[0].title == "Python Backend Developer"
    assert offers[0].company == "CloudWorks"
    assert offers[0].work_mode == WorkMode.REMOTE
    assert offers[0].salary_min == 3500.0


def test_jobspy_ingestor_passes_config_params_and_normalizes_rows() -> None:
    captured: list[dict[str, Any]] = []

    def fake_scrape(**kwargs: Any) -> list[dict[str, Any]]:
        captured.append(kwargs)
        return [
            {
                "id": "js-1",
                "title": "Operations Specialist",
                "company": "Harbor Corp",
                "job_url": "https://jobs.example.test/js-1",
                "location": "Remote",
                "is_remote": True,
                "min_amount": 2000,
                "max_amount": 2800,
                "currency": "USD",
                "description": "Manage daily schedules.",
            }
        ]

    cfg = IngestorConfig(
        id="jobspy-test",
        type="jobspy",
        enabled=True,
        params={
            "sites": ["indeed", "glassdoor"],
            "search_terms": ["operations"],
            "country_indeed": "USA",
            "results_wanted": 10,
            "hours_old": 24,
        },
    )
    ingestor = JobSpyIngestor(cfg, EnvSettings(_env_file=None), scrape_fn=fake_scrape)
    offers = ingestor.fetch()

    assert len(captured) == 1
    assert captured[0]["site_name"] == ["indeed", "glassdoor"]
    assert captured[0]["country_indeed"] == "USA"
    assert len(offers) == 1
    assert offers[0].work_mode == WorkMode.REMOTE


def test_apify_ingestor_invokes_configured_actor_and_reads_dataset() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class FakeActor:
        def __init__(self, actor_id: str) -> None:
            self.actor_id = actor_id

        def call(self, *, run_input: dict[str, Any]) -> dict[str, Any]:
            calls.append((self.actor_id, run_input))
            return {"defaultDatasetId": "ds-123"}

    class FakeDataset:
        def iterate_items(self) -> list[dict[str, Any]]:
            return [
                {
                    "id": "ap-1",
                    "title": "Front Desk Coordinator",
                    "companyName": "Bay Hotel",
                    "jobUrl": "https://portal.example.test/oferta/1",
                    "city": "Center",
                    "modality": "Presencial",
                    "description": "Guest reception and reservations.",
                }
            ]

    class FakeClient:
        def actor(self, actor_id: str) -> FakeActor:
            return FakeActor(actor_id)

        def dataset(self, dataset_id: str) -> FakeDataset:
            assert dataset_id == "ds-123"
            return FakeDataset()

    cfg = IngestorConfig(
        id="apify-regional",
        type="apify",
        enabled=True,
        params={
            "actor_id": "example-org/sample-jobs-actor",
            "input_payload": {"query": "reception"},
        },
    )
    env = EnvSettings(_env_file=None, APIFY_API_TOKEN="test-token")
    ingestor = ApifyIngestor(cfg, env, client_factory=lambda _t: FakeClient())
    offers = ingestor.fetch()

    assert calls == [("example-org/sample-jobs-actor", {"query": "reception"})]
    assert len(offers) == 1
    assert offers[0].work_mode == WorkMode.ONSITE
    assert offers[0].company == "Bay Hotel"


def test_imap_eml_parser_and_readonly_mailbox_access() -> None:
    msg = EmailMessage()
    msg["From"] = "jobalerts-noreply@linkedin.com"
    msg["Subject"] = "New jobs matching Backend Engineer"
    msg.set_content("Plain fallback")
    msg.add_alternative(
        """
        <html><body>
          <a href="https://www.linkedin.com/jobs/view/4012345678?trk=email">
            Backend Engineer - Northstar Labs
          </a>
          <a href="https://www.linkedin.com/jobs/unsubscribe">Unsubscribe</a>
        </body></html>
        """,
        subtype="html",
    )
    raw_eml = msg.as_bytes()

    parsed = parse_eml_message(raw_eml, "imap-alerts")
    assert len(parsed) == 1
    assert parsed[0].external_id == "linkedin-4012345678"
    assert parsed[0].title == "Backend Engineer"
    assert parsed[0].company == "Northstar Labs"

    select_calls: list[tuple[str, bool]] = []

    class FakeImap:
        def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
            return "OK", [b"logged in"]

        def select(self, mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
            select_calls.append((mailbox, readonly))
            return "OK", [b"1"]

        def search(self, charset: Any, criteria: str) -> tuple[str, list[bytes]]:
            return "OK", [b"1"]

        def fetch(self, msg_id: bytes, parts: str) -> tuple[str, list[Any]]:
            return "OK", [(b"1 (RFC822)", raw_eml)]

        def logout(self) -> tuple[str, list[bytes]]:
            return "BYE", [b"bye"]

    cfg = IngestorConfig(
        id="imap-alerts",
        type="imap_eml",
        enabled=True,
        params={"allowed_senders": ["linkedin.com"], "subject_keywords": ["jobs"]},
    )
    env = EnvSettings(
        _env_file=None,
        IMAP_HOST="imap.example.test",
        IMAP_USER="reader@example.test",
        IMAP_PASSWORD="secret",
    )
    ingestor = ImapEmlIngestor(cfg, env, imap_factory=lambda _h, _p: FakeImap())
    offers = ingestor.fetch()

    assert select_calls == [("INBOX", True)]
    assert len(offers) == 1
    assert offers[0].external_id == "linkedin-4012345678"


def test_normalize_work_mode_handles_nan_numbers_and_labels() -> None:
    assert normalize_work_mode(float("nan")) is None
    assert normalize_work_mode(123.0) is None
    assert normalize_work_mode("Híbrido") == WorkMode.HYBRID
    assert normalize_work_mode(True) == WorkMode.REMOTE
    assert normalize_work_mode(False) is None
    assert normalize_work_mode(None) is None


def test_base_ingestor_active_tracks_and_default_fetch_detail() -> None:
    class DummyIngestor(BaseIngestor):
        def fetch(self) -> list[JobOffer]:
            return []

    cfg = IngestorConfig(id="dummy-1", type="dummy", enabled=True)
    ingestor = DummyIngestor(cfg, EnvSettings(_env_file=None))

    assert ingestor.active_tracks == ()
    assert ingestor.fetch_detail("https://example.test/job/1") is None

    track = TrackProfile(track_id="backend-dev", enabled=True)
    ingestor.set_active_tracks([track])
    assert ingestor.active_tracks == (track,)
