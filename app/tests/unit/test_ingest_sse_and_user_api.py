"""Unit and integration tests for multi-user API endpoints, filters, and live SSE ingest."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.backend.api.ingest_runner import IngestJobManager
from app.backend.api.main import create_app
from app.backend.ingestors.base import BaseIngestor, compute_dedup_hash
from app.backend.pipeline import run_ingestion_pipeline
from app.hermes.profiles import (
    save_app_config_yaml,
    save_master_facts_yaml,
    save_track_profile_yaml,
    save_user_profile_yaml,
)
from app.shared.config import EnvSettings, RuntimeBundle, load_master_facts, load_user_bundle
from app.shared.contracts import (
    AppYamlConfig,
    CvSettings,
    HermesConfig,
    IngestorConfig,
    JobOffer,
    LexicalScoringConfig,
    TrackProfile,
    UserProfile,
    WorkMode,
)
from app.shared.db import init_db
from app.tests.conftest import StaticTestIngestor

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


class _BlockingIngestor(BaseIngestor):
    """Fake ingestor that pauses on a threading.Event to test 409 lock determinism."""

    def __init__(
        self,
        ingestor_id: str,
        offers: list[JobOffer],
        started_evt: threading.Event,
        release_evt: threading.Event,
    ) -> None:
        self._id = ingestor_id
        self._offers = list(offers)
        self._started_evt = started_evt
        self._release_evt = release_evt

    @property
    def ingestor_id(self) -> str:
        return self._id

    def fetch(self) -> list[JobOffer]:
        self._started_evt.set()
        self._release_evt.wait(timeout=5.0)
        return list(self._offers)


def _build_multi_user_workspace(tmp_path: Path) -> EnvSettings:
    data_dir = tmp_path / "data"
    users_dir = data_dir / "users"
    config_path = data_dir / "config.yaml"
    db_path = data_dir / "jobs.sqlite"

    cfg = AppYamlConfig(
        app={
            "timezone": "UTC",
            "default_currency": "USD",
            "default_locale": "es",
            "data_dir": str(data_dir),
        },
        hermes=HermesConfig(provider="mock"),
        ingestors=[
            IngestorConfig(id="portal-a", type="json_api", enabled=True, params={}),
            IngestorConfig(id="portal-b", type="json_api", enabled=True, params={}),
            IngestorConfig(id="legacy-imap", type="imap_eml", enabled=False, params={}),
        ],
    )
    save_app_config_yaml(cfg.model_dump(mode="json"), config_path)

    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")

    # User 1: user-alpha (cv_enabled=True, 2 tracks)
    alpha_user = UserProfile(
        user_id="user-alpha",
        display_name="Alpha Dev",
        cv_enabled=True,
        default_max_active_days=14,
    )
    save_user_profile_yaml(alpha_user.model_dump(mode="json"), users_dir, db_path=db_path)
    save_master_facts_yaml(
        facts.model_dump(mode="json"), users_dir / "user-alpha" / "master_facts.yaml"
    )
    alpha_track_primary = TrackProfile(
        track_id="backend-cloud",
        display_name="Backend Cloud",
        enabled=True,
        is_default=True,
        experience_level="junior",
        search_queries=["python backend"],
        target_roles=["Backend Engineer"],
        locations=["Remote"],
        work_modes=[WorkMode.REMOTE],
        cv_settings=CvSettings(locale="en", theme="classic"),
        ingestors=["portal-a", "portal-b"],
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 8.0, "fastapi": 5.0, "docker": 3.0},
            max_active_days=14,
            min_score=0.0,
        ),
    )
    alpha_track_secondary = TrackProfile(
        track_id="general-ops",
        display_name="General Ops",
        enabled=True,
        is_default=False,
        search_queries=["support"],
        target_roles=["Operations Analyst"],
        ingestors=["portal-a"],
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"operations": 6.0, "python": 2.0},
            max_active_days=10,
            min_score=0.0,
        ),
    )
    save_track_profile_yaml(
        alpha_track_primary.model_dump(mode="json"),
        users_dir / "user-alpha" / "tracks",
        db_path=db_path,
        user_id="user-alpha",
    )
    save_track_profile_yaml(
        alpha_track_secondary.model_dump(mode="json"),
        users_dir / "user-alpha" / "tracks",
        db_path=db_path,
        user_id="user-alpha",
    )

    # User 2: user-beta (cv_enabled=False, 1 track)
    beta_user = UserProfile(
        user_id="user-beta",
        display_name="Beta Design",
        cv_enabled=False,
        default_max_active_days=21,
    )
    save_user_profile_yaml(beta_user.model_dump(mode="json"), users_dir, db_path=db_path)
    save_master_facts_yaml(
        facts.model_dump(mode="json"), users_dir / "user-beta" / "master_facts.yaml"
    )
    beta_track = TrackProfile(
        track_id="visual-design",
        display_name="Visual Design",
        enabled=True,
        is_default=True,
        experience_level="senior",
        search_queries=["brand designer"],
        target_roles=["Brand Designer"],
        locations=["Remote"],
        ingestors=["portal-a"],
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"figma": 8.0, "branding": 5.0},
            max_active_days=21,
            min_score=0.0,
        ),
    )
    save_track_profile_yaml(
        beta_track.model_dump(mode="json"),
        users_dir / "user-beta" / "tracks",
        db_path=db_path,
        user_id="user-beta",
    )

    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=config_path,
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="mock",
    )

    now = datetime.now(UTC)
    alpha_offers = [
        JobOffer(
            source_id="portal-a",
            external_id="a-recent-high",
            dedup_hash=compute_dedup_hash(
                "portal-a", "Python FastAPI Engineer", "CloudCo", "https://example.test/a1"
            ),
            title="Python FastAPI Engineer",
            company="CloudCo",
            url="https://example.test/a1",
            location="Remote",
            work_mode=WorkMode.REMOTE,
            description_raw="Python FastAPI Docker microservices.",
            published_at=now - timedelta(days=1),
            raw_payload={"contact_email": "jobs@cloudco.example"},
        ),
        JobOffer(
            source_id="portal-b",
            external_id="b-old-low",
            dedup_hash=compute_dedup_hash(
                "portal-b", "Junior Support Helper", "OldCo", "https://example.test/b1"
            ),
            title="Junior Support Helper",
            company="OldCo",
            url="https://example.test/b1",
            location="Remote",
            work_mode=WorkMode.REMOTE,
            description_raw="General docker assistance.",
            published_at=now - timedelta(days=20),
            raw_payload={},
        ),
    ]
    beta_offers = [
        JobOffer(
            source_id="portal-a",
            external_id="design-1",
            dedup_hash=compute_dedup_hash(
                "portal-a", "Senior Brand Designer", "StudioX", "https://example.test/d1"
            ),
            title="Senior Brand Designer",
            company="StudioX",
            url="https://example.test/d1",
            location="Remote",
            work_mode=WorkMode.REMOTE,
            description_raw="Figma branding identity systems.",
            published_at=now - timedelta(days=2),
            raw_payload={"contact_email": "talento@studiox.example"},
        ),
    ]

    run_ingestion_pipeline(
        load_user_bundle(env, user_id="user-alpha"),
        dry_run=False,
        clean_before=False,
        ingestors=[
            StaticTestIngestor("portal-a", [alpha_offers[0]]),
            StaticTestIngestor("portal-b", [alpha_offers[1]]),
        ],
    )
    run_ingestion_pipeline(
        load_user_bundle(env, user_id="user-beta"),
        dry_run=False,
        clean_before=False,
        ingestors=[StaticTestIngestor("portal-a", beta_offers)],
    )
    return env


def test_users_list_and_put_update_with_anti_pii_and_imap_omitted_from_health(
    tmp_path: Path,
) -> None:
    env = _build_multi_user_workspace(tmp_path)
    client = TestClient(create_app(env))

    res = client.get("/api/users")
    assert res.status_code == 200
    users = {u["user_id"]: u for u in res.json()["users"]}
    assert set(users) == {"user-alpha", "user-beta"}
    assert users["user-alpha"]["cv_enabled"] is True
    assert users["user-alpha"]["tracks_count"] == 2
    assert users["user-alpha"]["active_tracks_count"] == 2
    assert users["user-beta"]["cv_enabled"] is False
    assert users["user-beta"]["tracks_count"] == 1
    assert users["user-beta"]["default_max_active_days"] == 21

    # Update user-beta self-service settings
    upd = client.put(
        "/api/users/user-beta",
        json={
            "display_name": "Beta Creative",
            "cv_enabled": True,
            "default_max_active_days": 30,
        },
    )
    assert upd.status_code == 200
    body = upd.json()
    assert body["display_name"] == "Beta Creative"
    assert body["cv_enabled"] is True
    assert body["default_max_active_days"] == 30

    # Persisted to user.yaml
    reloaded = load_user_bundle(env, user_id="user-beta")
    assert reloaded.user.display_name == "Beta Creative"
    assert reloaded.user.cv_enabled is True
    assert reloaded.user.default_max_active_days == 30

    # Rejects PII in display_name with 422
    bad_pii = client.put(
        "/api/users/user-beta",
        json={"display_name": "beta.person@example.com"},
    )
    assert bad_pii.status_code == 422

    # Unknown user returns 404
    assert client.put("/api/users/unknown-user", json={"cv_enabled": False}).status_code == 404

    # Health omits disabled imap_eml ingestor
    health = client.get("/health/scrapers")
    assert health.status_code == 200
    ingestor_ids = [item["ingestor_id"] for item in health.json()["ingestors"]]
    assert "legacy-imap" not in ingestor_ids
    assert "portal-a" in ingestor_ids


def test_multi_user_isolation_filters_contact_email_reject_cleanup_and_manual_offer(
    tmp_path: Path,
) -> None:
    env = _build_multi_user_workspace(tmp_path)
    client = TestClient(create_app(env))

    # Tracks are strictly isolated per user
    alpha_tracks = client.get("/api/users/user-alpha/tracks").json()["tracks"]
    beta_tracks = client.get("/api/users/user-beta/tracks").json()["tracks"]
    assert {t["track_id"] for t in alpha_tracks} == {"backend-cloud", "general-ops"}
    assert {t["track_id"] for t in beta_tracks} == {"visual-design"}
    assert beta_tracks[0]["effective_cv_enabled"] is False

    # Jobs filters: source_id, max_age_days, min_lexical_score
    all_alpha = client.get(
        "/api/users/user-alpha/jobs",
        params={"track_id": "backend-cloud"},
    ).json()
    assert all_alpha["total"] == 2

    only_portal_a = client.get(
        "/api/users/user-alpha/jobs",
        params={"track_id": "backend-cloud", "source_id": "portal-a"},
    ).json()
    assert only_portal_a["total"] == 1
    assert only_portal_a["items"][0]["job"]["external_id"] == "a-recent-high"

    recent_only = client.get(
        "/api/users/user-alpha/jobs",
        params={"track_id": "backend-cloud", "max_age_days": 5},
    ).json()
    assert recent_only["total"] == 1
    assert recent_only["items"][0]["job"]["external_id"] == "a-recent-high"

    high_score = client.get(
        "/api/users/user-alpha/jobs",
        params={"track_id": "backend-cloud", "min_lexical_score": 15.0},
    ).json()
    assert high_score["total"] == 1
    assert high_score["items"][0]["job"]["external_id"] == "a-recent-high"

    # Detail exposes contact_email from raw_payload
    job_id_alpha = only_portal_a["items"][0]["job"]["id"]
    detail = client.get(f"/api/users/user-alpha/jobs/{job_id_alpha}")
    assert detail.status_code == 200
    assert detail.json()["contact_email"] == "jobs@cloudco.example"

    # Reject permanently removes only for user-alpha
    beta_job = client.get(
        "/api/users/user-beta/jobs",
        params={"track_id": "visual-design"},
    ).json()["items"][0]["job"]
    reject_res = client.post(f"/api/users/user-alpha/jobs/{job_id_alpha}/reject")
    assert reject_res.status_code == 200
    assert reject_res.json()["rejected"] is True
    after_reject = client.get(
        "/api/users/user-alpha/jobs",
        params={"track_id": "backend-cloud", "source_id": "portal-a"},
    ).json()
    assert after_reject["total"] == 0
    # Beta's job is untouched
    assert (
        client.get(
            "/api/users/user-beta/jobs",
            params={"track_id": "visual-design"},
        ).json()["total"]
        == 1
    )

    # Cleanup removes the 20-day-old ignored offer for user-alpha (> 14 days)
    cleanup_res = client.post("/api/users/user-alpha/cleanup")
    assert cleanup_res.status_code == 200
    cleanup_body = cleanup_res.json()
    assert cleanup_body["user_id"] == "user-alpha"
    assert cleanup_body["removed_matches"] >= 1
    assert cleanup_body["protected_kept"] == 0

    # Manual offer creation evaluates lexical score and returns JobDetailResponse
    manual_res = client.post(
        "/api/users/user-beta/jobs/manual",
        json={
            "title": "Lead Brand & Packaging Designer",
            "company": "Craft Studio",
            "url": "https://craft.example/jobs/lead-brand",
            "description": "Senior branding and Figma design systems.",
            "location": "Remote",
            "track_id": "visual-design",
        },
    )
    assert manual_res.status_code == 201
    manual_body = manual_res.json()
    assert manual_body["job"]["company"] == "Craft Studio"
    assert len(manual_body["matches"]) == 1
    assert manual_body["matches"][0]["track_id"] == "visual-design"
    assert manual_body["matches"][0]["lexical_score"] > 0

    # Application isolation per user
    app_res = client.put(
        f"/api/users/user-beta/jobs/{beta_job['id']}/tracks/visual-design/application",
        json={"status": "applied", "notes": "Sent portfolio link"},
    )
    assert app_res.status_code == 200
    assert app_res.json()["application"]["status"] == "applied"
    assert client.get("/api/users/user-beta/applications").json()["total"] == 1
    assert client.get("/api/users/user-alpha/applications").json()["total"] == 0


def test_user_track_scoring_updates_switches_exclusive_default_and_recalculates(
    tmp_path: Path,
) -> None:
    env = _build_multi_user_workspace(tmp_path)
    client = TestClient(create_app(env))

    res = client.put(
        "/api/users/user-alpha/tracks/general-ops/scoring",
        json={
            "display_name": "Ops & Automation",
            "enabled": True,
            "is_default": True,
            "cv_enabled": False,
            "experience_level": "mid",
            "ingestors": ["portal-a"],
            "search_queries": ["python operations"],
            "target_roles": ["Ops Engineer"],
            "required_keywords": [],
            "preferred_keywords": ["python"],
            "dealbreakers": [],
            "locations": ["Remote"],
            "lexical_scoring": {
                "keyword_weights": {"python": 10.0, "fastapi": 5.0},
                "max_active_days": 30,
                "max_years_experience": 3,
                "experience_years_mode": "penalize",
                "enforce_max_active_days": True,
                "apply_experience_filter_by_source": {"portal-a": True},
            },
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["config"]["display_name"] == "Ops & Automation"
    assert body["config"]["is_default"] is True
    assert body["config"]["cv_enabled"] is False
    assert body["config"]["effective_cv_enabled"] is False
    assert body["config"]["experience_level"] == "mid"
    assert body["config"]["ingestors"] == ["portal-a"]
    assert body["config"]["lexical_scoring"]["max_years_experience"] == 3
    assert body["config"]["lexical_scoring"]["max_active_days"] == 30
    assert body["recalculated_matches"] >= 1
    assert body["passed_matches"] >= 1

    # Exclusive is_default: backend-cloud was demoted to False for user-alpha,
    # while user-beta's visual-design stays True
    alpha_reloaded = load_user_bundle(env, user_id="user-alpha")
    assert alpha_reloaded.tracks["general-ops"].is_default is True
    assert alpha_reloaded.tracks["backend-cloud"].is_default is False
    beta_reloaded = load_user_bundle(env, user_id="user-beta")
    assert beta_reloaded.tracks["visual-design"].is_default is True


def test_live_ingest_run_returns_202_blocks_concurrent_with_409_and_streams_sse(
    tmp_path: Path,
) -> None:
    env = _build_multi_user_workspace(tmp_path)
    started_evt = threading.Event()
    release_evt = threading.Event()
    now = datetime.now(UTC)
    live_offer = JobOffer(
        source_id="portal-a",
        external_id="live-sse-1",
        dedup_hash=compute_dedup_hash(
            "portal-a", "Python SSE Architect", "StreamCorp", "https://example.test/sse1"
        ),
        title="Python SSE Architect",
        company="StreamCorp",
        url="https://example.test/sse1",
        location="Remote",
        work_mode=WorkMode.REMOTE,
        description_raw="Python FastAPI streaming services.",
        published_at=now,
    )

    def _ingestors_factory(_bundle: RuntimeBundle) -> list[BaseIngestor]:
        return [_BlockingIngestor("portal-a", [live_offer], started_evt, release_evt)]

    manager = IngestJobManager(ingestors_factory=_ingestors_factory)
    client = TestClient(create_app(env, ingest_manager=manager))

    # First run starts cleanly with 202
    first = client.post(
        "/api/users/user-alpha/ingest/run",
        json={"track_id": "backend-cloud", "ingestor_ids": ["portal-a"]},
    )
    assert first.status_code == 202
    first_body = first.json()
    assert first_body["status"] == "running"
    assert first_body["user_id"] == "user-alpha"
    assert first_body["run_id"]

    assert started_evt.wait(timeout=3.0), "Background ingest worker did not reach fetch()"

    # Second concurrent run for same user is blocked with 409 Conflict
    second = client.post(
        "/api/users/user-alpha/ingest/run",
        json={"track_id": "backend-cloud"},
    )
    assert second.status_code == 409

    # Status endpoint reports running
    status_mid = client.get("/api/users/user-alpha/ingest/status")
    assert status_mid.status_code == 200
    assert status_mid.json()["status"] == "running"

    # Release worker and consume SSE stream
    release_evt.set()
    events: list[dict[str, object]] = []
    with client.stream("GET", "/api/users/user-alpha/ingest/stream") as stream_res:
        assert stream_res.status_code == 200
        assert stream_res.headers["content-type"].startswith("text/event-stream")
        for line in stream_res.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[len("data: ") :]))

    stages = [str(ev["stage"]) for ev in events]
    assert "cleaning" in stages
    assert "scraping" in stages
    assert "ingestor_done" in stages
    assert "recalculating" in stages
    assert stages[-1] == "done"

    # Status now reports completed and new job was persisted in SQLite
    status_done = client.get("/api/users/user-alpha/ingest/status")
    assert status_done.status_code == 200
    assert status_done.json()["status"] == "completed"

    conn = init_db(env.jobhunter_db_path)
    try:
        row = conn.execute(
            "SELECT id, title FROM jobs WHERE external_id = 'live-sse-1';"
        ).fetchone()
        assert row is not None
        assert row["title"] == "Python SSE Architect"
    finally:
        conn.close()


def test_user_scoped_cv_prepare_idle_sse_and_unfiltered_job_isolation(tmp_path: Path) -> None:
    env = _build_multi_user_workspace(tmp_path)
    client = TestClient(create_app(env))

    # Idle status and SSE stream before any run return cleanly without hanging
    idle_status = client.get("/api/users/user-beta/ingest/status")
    assert idle_status.status_code == 200
    assert idle_status.json()["status"] == "idle"

    idle_events: list[dict[str, object]] = []
    with client.stream("GET", "/api/users/user-beta/ingest/stream") as stream_res:
        assert stream_res.status_code == 200
        for line in stream_res.iter_lines():
            if line.startswith("data: "):
                idle_events.append(json.loads(line[len("data: ") :]))
    assert len(idle_events) == 1
    assert idle_events[0]["stage"] == "idle"
    assert client.get("/api/users/nonexistent/ingest/stream").status_code == 404

    # Without track_id, /api/users/{user_id}/jobs still isolates each user's offers
    alpha_all = client.get("/api/users/user-alpha/jobs").json()
    beta_all = client.get("/api/users/user-beta/jobs").json()
    alpha_ext = {item["job"]["external_id"] for item in alpha_all["items"]}
    beta_ext = {item["job"]["external_id"] for item in beta_all["items"]}
    assert "design-1" not in alpha_ext
    assert beta_ext == {"design-1"}

    # User-scoped CV prepare returns user-scoped download URL and renders PDF
    alpha_job_id = next(
        item["job"]["id"]
        for item in alpha_all["items"]
        if item["job"]["external_id"] == "a-recent-high"
    )
    prep = client.post(f"/api/users/user-alpha/jobs/{alpha_job_id}/tracks/backend-cloud/prepare")
    assert prep.status_code == 200
    expected_url = f"/api/users/user-alpha/jobs/{alpha_job_id}/tracks/backend-cloud/cv.pdf"
    assert prep.json()["cv_download_url"] == expected_url

    pdf_res = client.get(expected_url)
    assert pdf_res.status_code == 200
    assert pdf_res.headers["content-type"].startswith("application/pdf")
    assert pdf_res.content[:5] == b"%PDF-"
