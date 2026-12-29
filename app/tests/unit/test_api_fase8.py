"""Unit and integration tests for Fase 8 operational API endpoints."""

from __future__ import annotations

import json
import stat
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.backend.api.ingest_runner import IngestJobManager
from app.backend.api.main import create_app
from app.backend.ingestors import BaseIngestor, IngestorRegistry
from app.backend.ingestors.base import compute_dedup_hash
from app.backend.llm.hermes_client import HermesClient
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
    FormAnswers,
    HermesConfig,
    IngestorConfig,
    JobOffer,
    LexicalScoringConfig,
    SalaryExpectation,
    SalaryPeriod,
    TrackProfile,
    UserProfile,
    WorkMode,
)
from app.shared.db import init_db, write_transaction
from app.tests.conftest import StaticTestIngestor

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


class _DetailFetchingIngestor(BaseIngestor):
    """Fake ingestor returning a configurable detail text and recording calls."""

    def __init__(self, ingestor_id: str, detail_by_url: dict[str, str | None]) -> None:
        self._id = ingestor_id
        self._detail_by_url = detail_by_url
        self.detail_calls: list[str] = []

    @property
    def ingestor_id(self) -> str:
        return self._id

    def fetch(self) -> list[JobOffer]:
        return []

    def fetch_detail(self, offer_url: str) -> str | None:
        self.detail_calls.append(offer_url)
        return self._detail_by_url.get(offer_url)


class _TrackRecordingIngestor(BaseIngestor):
    """Fake ingestor that records the active_tracks passed by the pipeline."""

    def __init__(self, ingestor_id: str, offers: list[JobOffer]) -> None:
        self._id = ingestor_id
        self._offers = list(offers)
        self.seen_track_ids: list[str] = []

    @property
    def ingestor_id(self) -> str:
        return self._id

    def set_active_tracks(self, tracks: list[TrackProfile]) -> None:
        self.seen_track_ids = [t.track_id for t in tracks]

    def fetch(self) -> list[JobOffer]:
        return list(self._offers)


def _build_fase8_workspace(tmp_path: Path) -> EnvSettings:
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
            IngestorConfig(id="portal-a", type="fake_detail", enabled=True, params={}),
        ],
    )
    save_app_config_yaml(cfg.model_dump(mode="json"), config_path)

    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")

    user = UserProfile(
        user_id="user-alpha",
        display_name="Alpha Dev",
        cv_enabled=True,
        default_max_active_days=14,
    )
    save_user_profile_yaml(user.model_dump(mode="json"), users_dir, db_path=db_path)
    save_master_facts_yaml(
        facts.model_dump(mode="json"), users_dir / "user-alpha" / "master_facts.yaml"
    )

    tracks = [
        TrackProfile(
            track_id="backend-cloud",
            display_name="Backend Cloud",
            purpose="Primary backend architecture role.",
            enabled=True,
            is_default=True,
            experience_level="mid",
            search_queries=["python backend"],
            target_roles=["Backend Engineer"],
            locations=["Remote"],
            work_modes=[WorkMode.REMOTE],
            salary_expectation=SalaryExpectation(
                min=4000, max=6000, currency="USD", period=SalaryPeriod.MONTHLY
            ),
            availability="2 weeks",
            form_answers=FormAnswers(
                introduction="Backend engineer with Python and FastAPI.",
                salary_note="USD 4k-6k",
                availability_note="2 weeks notice",
            ),
            cv_settings=CvSettings(
                locale="es",
                theme="classic",
                max_pages=1,
                default_language="es",
                underline_links=True,
                evidence_tags=["tech"],
            ),
            ingestors=["portal-a"],
            lexical_scoring=LexicalScoringConfig(
                keyword_weights={
                    "python": 6.0,
                    "fastapi": 8.0,
                    "docker": 5.0,
                    "kubernetes": 5.0,
                },
                max_active_days=14,
                min_score=0.0,
            ),
        ),
        TrackProfile(
            track_id="general-ops",
            display_name="General Ops",
            enabled=True,
            is_default=False,
            search_queries=["operations"],
            target_roles=["Operations Specialist"],
            ingestors=["portal-a"],
            lexical_scoring=LexicalScoringConfig(
                keyword_weights={"operations": 6.0, "python": 4.0},
                max_active_days=14,
                min_score=0.0,
            ),
        ),
        TrackProfile(
            track_id="bridge-support",
            display_name="Bridge Support",
            enabled=True,
            is_default=False,
            search_queries=["support"],
            target_roles=["Support Engineer"],
            ingestors=["portal-a"],
            lexical_scoring=LexicalScoringConfig(
                keyword_weights={"support": 6.0, "python": 3.0},
                max_active_days=14,
                min_score=0.0,
            ),
        ),
    ]
    for track in tracks:
        save_track_profile_yaml(
            track.model_dump(mode="json"),
            users_dir / "user-alpha" / "tracks",
            db_path=db_path,
            user_id="user-alpha",
        )

    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=config_path,
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="mock",
    )

    now = datetime.now(UTC)
    long_initial_desc = (
        "Python Backend Engineer opportunity building APIs for distributed systems. "
        + ("We value clean architecture, automated testing, and reliable deployments. " * 4)
    )
    assert len(long_initial_desc) > 250

    offers = [
        JobOffer(
            source_id="portal-a",
            external_id="offer-1",
            dedup_hash=compute_dedup_hash(
                "portal-a", "Backend Engineer", "CloudCo", "https://example.test/jobs/offer-1"
            ),
            title="Backend Engineer",
            company="CloudCo",
            url="https://example.test/jobs/offer-1",
            location="Remote",
            work_mode=WorkMode.REMOTE,
            description_raw=long_initial_desc,
            published_at=now - timedelta(days=1),
        ),
        JobOffer(
            source_id="portal-a",
            external_id="offer-legacy",
            dedup_hash=compute_dedup_hash(
                "portal-a", "Operations Lead", "OpsCo", "https://example.test/jobs/offer-legacy"
            ),
            title="Operations Lead",
            company="OpsCo",
            url="https://example.test/jobs/offer-legacy",
            location="Remote",
            work_mode=WorkMode.REMOTE,
            description_raw="Operations coordination with Python automation.",
            published_at=now - timedelta(days=1),
        ),
    ]

    run_ingestion_pipeline(
        load_user_bundle(env, user_id="user-alpha"),
        dry_run=False,
        clean_before=False,
        ingestors=[StaticTestIngestor("portal-a", offers)],
    )
    return env


def test_enrich_job_forced_updates_description_recalculates_lexical_and_preserves_ai_score(
    tmp_path: Path,
) -> None:
    env = _build_fase8_workspace(tmp_path)
    conn = init_db(env.jobhunter_db_path)
    try:
        row = conn.execute(
            "SELECT id, description_raw FROM jobs WHERE external_id = 'offer-1';"
        ).fetchone()
        assert row is not None
        job_id = int(row["id"])
        initial_desc = str(row["description_raw"])
        assert len(initial_desc) > 250

        before_match = conn.execute(
            "SELECT lexical_score FROM job_matches "
            "WHERE user_id = 'user-alpha' AND job_id = ? AND track_id = 'backend-cloud';",
            (job_id,),
        ).fetchone()
        assert before_match is not None
        initial_lexical = float(before_match["lexical_score"])

        scored_at_stamp = "2026-12-28T10:00:00Z"
        with write_transaction(conn):
            conn.execute(
                """
                UPDATE job_matches
                SET score_grade = 'A',
                    score_numeric = 93.0,
                    ats_keywords_matched_json = '["Python"]',
                    ats_keywords_missing_json = '["Kubernetes"]',
                    rationale = 'AI rationale preserved.',
                    scored_at = ?
                WHERE user_id = 'user-alpha' AND job_id = ? AND track_id = 'backend-cloud';
                """,
                (scored_at_stamp, job_id),
            )
    finally:
        conn.close()

    enriched_text = (
        initial_desc + " Deep expertise in FastAPI, Docker, Kubernetes, and operations automation."
    )
    fake_ingestor = _DetailFetchingIngestor(
        "portal-a", {"https://example.test/jobs/offer-1": enriched_text}
    )
    registry = IngestorRegistry()
    registry.register("fake_detail", lambda *, config, env: fake_ingestor)  # type: ignore[arg-type]

    client = TestClient(create_app(env, ingestor_registry=registry))
    res = client.post(f"/api/users/user-alpha/jobs/{job_id}/enrich")
    assert res.status_code == 200
    body = res.json()

    assert body["enriched"] is True
    assert body["previous_length"] == len(initial_desc.strip())
    assert body["new_length"] == len(enriched_text.strip())
    assert body["new_length"] > body["previous_length"]
    assert body["recalculated_matches"] >= 1
    assert fake_ingestor.detail_calls == ["https://example.test/jobs/offer-1"]
    assert body["detail"]["description_raw"] == enriched_text.strip()

    backend_match = next(m for m in body["detail"]["matches"] if m["track_id"] == "backend-cloud")
    assert backend_match["lexical_score"] > initial_lexical
    assert backend_match["lexical_breakdown"] is not None
    assert backend_match["score_grade"] == "A"
    assert backend_match["score_numeric"] == 93.0
    assert backend_match["rationale"] == "AI rationale preserved."
    assert backend_match["scored_at"] == scored_at_stamp

    # Calling again when fetch_detail returns nothing longer reports enriched=False
    res_again = client.post(f"/api/users/user-alpha/jobs/{job_id}/enrich")
    assert res_again.status_code == 200
    again_body = res_again.json()
    assert again_body["enriched"] is False
    assert again_body["previous_length"] == again_body["new_length"]
    assert again_body["recalculated_matches"] == 0


def test_prepare_cv_bilingual_downloads_both_pdfs_exposes_variants_and_legacy_fallback(
    tmp_path: Path,
) -> None:
    env = _build_fase8_workspace(tmp_path)
    conn = init_db(env.jobhunter_db_path)
    try:
        offer1_id = int(
            conn.execute("SELECT id FROM jobs WHERE external_id = 'offer-1';").fetchone()["id"]
        )
        legacy_id = int(
            conn.execute("SELECT id FROM jobs WHERE external_id = 'offer-legacy';").fetchone()["id"]
        )
    finally:
        conn.close()

    client = TestClient(create_app(env))

    prep = client.post(
        f"/api/users/user-alpha/jobs/{offer1_id}/prepare-cv",
        json={"track_id": "backend-cloud", "language": "both"},
    )
    assert prep.status_code == 200
    body = prep.json()
    assert set(body["cv_variants"]) == {"es", "en"}
    assert set(body["page_counts"]) == {"es", "en"}
    assert body["page_counts"]["es"] >= 1
    assert body["page_counts"]["en"] >= 1
    assert set(body["application"]["cv_variants"]) == {"es", "en"}

    # Download via new query-based route ?track_id=...&lang=es|en
    pdf_es = client.get(
        f"/api/users/user-alpha/jobs/{offer1_id}/cv.pdf",
        params={"track_id": "backend-cloud", "lang": "es"},
    )
    assert pdf_es.status_code == 200
    assert pdf_es.headers["content-type"].startswith("application/pdf")
    assert pdf_es.content[:5] == b"%PDF-"

    pdf_en = client.get(
        f"/api/users/user-alpha/jobs/{offer1_id}/cv.pdf",
        params={"track_id": "backend-cloud", "lang": "en"},
    )
    assert pdf_en.status_code == 200
    assert pdf_en.headers["content-type"].startswith("application/pdf")
    assert pdf_en.content[:5] == b"%PDF-"

    # Download via URLs returned inside cv_variants
    for variant_url in body["cv_variants"].values():
        v_res = client.get(variant_url)
        assert v_res.status_code == 200
        assert v_res.content[:5] == b"%PDF-"

    # Kanban /applications endpoint includes cv_variants
    apps_res = client.get("/api/users/user-alpha/applications")
    assert apps_res.status_code == 200
    app_items = apps_res.json()["items"]
    assert len(app_items) == 1
    assert set(app_items[0]["application"]["cv_variants"]) == {"es", "en"}

    # Legacy pre-Fase-8 record (cv_variants_json='{}', only cv_pdf_path set)
    legacy_pdf = env.jobhunter_data_dir / "cvs" / "user-alpha" / "general-ops" / "legacy.pdf"
    legacy_pdf.parent.mkdir(parents=True, exist_ok=True)
    legacy_pdf.write_bytes(b"%PDF-1.7\n%legacy-single\n")

    conn = init_db(env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                """
                INSERT INTO applications (
                    user_id, job_id, track_id, status, cv_pdf_path, cv_variants_json,
                    form_answers_json, updated_at
                )
                VALUES (
                    'user-alpha', ?, 'general-ops', 'prepared', ?, '{}', '{}',
                    '2026-12-27T10:00:00Z'
                );
                """,
                (legacy_id, str(legacy_pdf)),
            )
    finally:
        conn.close()

    legacy_no_lang = client.get(
        f"/api/users/user-alpha/jobs/{legacy_id}/cv.pdf",
        params={"track_id": "general-ops"},
    )
    assert legacy_no_lang.status_code == 200
    assert legacy_no_lang.content.startswith(b"%PDF-")

    legacy_with_lang = client.get(
        f"/api/users/user-alpha/jobs/{legacy_id}/cv.pdf",
        params={"track_id": "general-ops", "lang": "es"},
    )
    assert legacy_with_lang.status_code == 200
    assert legacy_with_lang.content.startswith(b"%PDF-")

    # Path traversal containment check on cv_variants_json
    outside_pdf = tmp_path / "escaped_secret.pdf"
    outside_pdf.write_bytes(b"%PDF-1.7\n%escaped\n")
    conn = init_db(env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                "UPDATE applications SET cv_variants_json = ? "
                "WHERE user_id = 'user-alpha' AND job_id = ? AND track_id = 'backend-cloud';",
                (json.dumps({"en": str(outside_pdf)}), offer1_id),
            )
    finally:
        conn.close()

    traversal = client.get(
        f"/api/users/user-alpha/jobs/{offer1_id}/cv.pdf",
        params={"track_id": "backend-cloud", "lang": "en"},
    )
    assert traversal.status_code == 404


def test_user_contact_get_and_put_persists_0600_without_touching_master_facts(
    tmp_path: Path,
) -> None:
    env = _build_fase8_workspace(tmp_path)
    facts_path = env.jobhunter_data_dir / "users" / "user-alpha" / "master_facts.yaml"
    original_facts_bytes = facts_path.read_bytes()

    client = TestClient(create_app(env))

    payload = {
        "schema_version": 1,
        "full_name": "Ada Lovelace",
        "email": "ada.private@example.com",
        "phone": "+598 99 123 456",
        "location": "Montevideo, Uruguay",
        "website": "https://adalovelace.example.com",
        "social_networks": [
            {"network": "LinkedIn", "url_or_handle": "https://linkedin.com/in/adalovelace"},
            {"network": "GitHub", "url_or_handle": "adalovelace"},
        ],
    }
    put_res = client.put("/api/users/user-alpha/contact", json=payload)
    assert put_res.status_code == 200
    assert put_res.json() == payload

    get_res = client.get("/api/users/user-alpha/contact")
    assert get_res.status_code == 200
    assert get_res.json() == payload

    contact_path = env.jobhunter_data_dir / "users" / "user-alpha" / "contact.yaml"
    assert contact_path.is_file()
    assert stat.S_IMODE(contact_path.stat().st_mode) == 0o600

    # master_facts.yaml must remain untouched and free of PII
    assert facts_path.read_bytes() == original_facts_bytes
    assert "ada.private@example.com" not in facts_path.read_text(encoding="utf-8")

    # Unknown user returns 404
    assert client.get("/api/users/ghost-user/contact").status_code == 404
    assert client.put("/api/users/ghost-user/contact", json=payload).status_code == 404

    # Invalid email returns HTTP 422 with clear Spanish message
    bad_email_payload = {**payload, "email": "invalido"}
    bad_res = client.put("/api/users/user-alpha/contact", json=bad_email_payload)
    assert bad_res.status_code == 422
    assert "correo" in bad_res.json()["detail"].lower()

    # Blank email remains allowed
    blank_email_payload = {**payload, "email": ""}
    blank_res = client.put("/api/users/user-alpha/contact", json=blank_email_payload)
    assert blank_res.status_code == 200
    assert blank_res.json()["email"] == ""


def test_track_cv_preview_pdf_returns_pdf_without_calling_hermes(tmp_path: Path) -> None:
    env = _build_fase8_workspace(tmp_path)

    def _forbid_hermes(_bundle: RuntimeBundle) -> HermesClient:
        msg = "HermesClient must never be invoked by cv-preview.pdf"
        raise AssertionError(msg)

    client = TestClient(create_app(env, client_factory=_forbid_hermes))

    res_es = client.get(
        "/api/users/user-alpha/tracks/backend-cloud/cv-preview.pdf",
        params={"lang": "es"},
    )
    assert res_es.status_code == 200
    assert res_es.headers["content-type"].startswith("application/pdf")
    assert res_es.content[:5] == b"%PDF-"

    res_en = client.get(
        "/api/users/user-alpha/tracks/backend-cloud/cv-preview.pdf",
        params={"lang": "en"},
    )
    assert res_en.status_code == 200
    assert res_en.headers["content-type"].startswith("application/pdf")
    assert res_en.content[:5] == b"%PDF-"

    assert (
        client.get("/api/users/user-alpha/tracks/unknown-track/cv-preview.pdf").status_code == 404
    )


def test_ingest_run_supports_multiple_track_ids_and_legacy_track_id(tmp_path: Path) -> None:
    env = _build_fase8_workspace(tmp_path)
    now = datetime.now(UTC)
    new_offer = JobOffer(
        source_id="portal-a",
        external_id="multi-track-offer-1",
        dedup_hash=compute_dedup_hash(
            "portal-a", "Python Ops Support", "MultiCo", "https://example.test/multi-1"
        ),
        title="Python Ops Support",
        company="MultiCo",
        url="https://example.test/multi-1",
        location="Remote",
        work_mode=WorkMode.REMOTE,
        description_raw="Python FastAPI operations and support.",
        published_at=now,
    )
    recorder = _TrackRecordingIngestor("portal-a", [new_offer])
    manager = IngestJobManager(ingestors_factory=lambda _b: [recorder])
    client = TestClient(create_app(env, ingest_manager=manager))

    start_res = client.post(
        "/api/users/user-alpha/ingest/run",
        json={"track_ids": ["backend-cloud", "general-ops"]},
    )
    assert start_res.status_code == 202
    assert start_res.json()["track_ids"] == ["backend-cloud", "general-ops"]

    # Wait for background ingest to finish
    for _ in range(100):
        st = client.get("/api/users/user-alpha/ingest/status").json()
        if st["status"] != "running":
            break
        time.sleep(0.02)
    assert st["status"] == "completed"
    assert recorder.seen_track_ids == ["backend-cloud", "general-ops"]

    conn = init_db(env.jobhunter_db_path)
    try:
        rows = conn.execute(
            """
            SELECT jm.track_id
            FROM job_matches AS jm
            JOIN jobs AS j ON j.id = jm.job_id
            WHERE jm.user_id = 'user-alpha' AND j.external_id = 'multi-track-offer-1';
            """
        ).fetchall()
        matched_tracks = {str(r["track_id"]) for r in rows}
    finally:
        conn.close()

    assert matched_tracks == {"backend-cloud", "general-ops"}
    assert "bridge-support" not in matched_tracks

    # Retrocompatible single track_id still works
    single_res = client.post(
        "/api/users/user-alpha/ingest/run",
        json={"track_id": "bridge-support"},
    )
    assert single_res.status_code == 202
    for _ in range(100):
        st2 = client.get("/api/users/user-alpha/ingest/status").json()
        if st2["status"] != "running":
            break
        time.sleep(0.02)
    assert st2["status"] == "completed"
    assert recorder.seen_track_ids == ["bridge-support"]

    # Unknown track_id inside track_ids returns 404
    bad_res = client.post(
        "/api/users/user-alpha/ingest/run",
        json={"track_ids": ["backend-cloud", "nonexistent-track"]},
    )
    assert bad_res.status_code == 404


def test_track_scoring_reads_and_persists_purpose_conditions_and_cv_settings(
    tmp_path: Path,
) -> None:
    env = _build_fase8_workspace(tmp_path)
    client = TestClient(create_app(env))

    get_res = client.get("/api/users/user-alpha/tracks/backend-cloud/scoring")
    assert get_res.status_code == 200
    initial = get_res.json()
    assert initial["display_name"] == "Backend Cloud"
    assert initial["purpose"] == "Primary backend architecture role."
    assert initial["work_modes"] == ["remote"]
    assert initial["salary_expectation"]["min"] == 4000
    assert initial["availability"] == "2 weeks"
    assert initial["form_answers"]["introduction"] == "Backend engineer with Python and FastAPI."
    assert initial["cv_settings"]["max_pages"] == 1
    assert initial["cv_settings"]["default_language"] == "es"
    assert initial["cv_settings"]["underline_links"] is True

    update_payload: dict[str, Any] = {
        "display_name": "Backend Distributed Systems",
        "purpose": "Senior backend roles focusing on Python APIs and cloud resilience.",
        "work_modes": ["remote", "hybrid"],
        "salary_expectation": {
            "min": 5000,
            "max": 7500,
            "currency": "USD",
            "period": "monthly",
        },
        "availability": "Immediate",
        "form_answers": {
            "introduction": "Distributed backend engineer focused on FastAPI.",
            "salary_note": "Target USD 5k-7.5k monthly",
            "availability_note": "Available immediately",
        },
        "cv_settings": {
            "locale": "en",
            "theme": "sb2nov",
            "max_pages": 2,
            "default_language": "en",
            "underline_links": False,
            "evidence_tags": ["backend", "cloud"],
        },
        "search_queries": ["python backend"],
        "target_roles": ["Backend Engineer"],
        "required_keywords": [],
        "preferred_keywords": ["python", "fastapi"],
        "dealbreakers": [],
        "locations": ["Remote"],
        "lexical_scoring": initial["lexical_scoring"],
    }
    put_res = client.put(
        "/api/users/user-alpha/tracks/backend-cloud/scoring",
        json=update_payload,
    )
    assert put_res.status_code == 200
    cfg = put_res.json()["config"]
    assert cfg["display_name"] == "Backend Distributed Systems"
    assert cfg["purpose"] == update_payload["purpose"]
    assert cfg["work_modes"] == ["remote", "hybrid"]
    assert cfg["salary_expectation"]["min"] == 5000
    assert cfg["salary_expectation"]["max"] == 7500
    assert cfg["availability"] == "Immediate"
    assert cfg["form_answers"]["salary_note"] == "Target USD 5k-7.5k monthly"
    assert cfg["cv_settings"]["max_pages"] == 2
    assert cfg["cv_settings"]["default_language"] == "en"
    assert cfg["cv_settings"]["underline_links"] is False
    assert cfg["cv_settings"]["evidence_tags"] == ["backend", "cloud"]

    # Reload YAML from disk and confirm persistence
    reloaded = load_user_bundle(env, user_id="user-alpha").tracks["backend-cloud"]
    assert reloaded.display_name == "Backend Distributed Systems"
    assert reloaded.purpose == update_payload["purpose"]
    assert reloaded.work_modes == [WorkMode.REMOTE, WorkMode.HYBRID]
    assert reloaded.salary_expectation.min == 5000
    assert reloaded.salary_expectation.max == 7500
    assert reloaded.availability == "Immediate"
    assert reloaded.form_answers.availability_note == "Available immediately"
    assert reloaded.cv_settings.max_pages == 2
    assert reloaded.cv_settings.default_language == "en"
    assert reloaded.cv_settings.underline_links is False
    assert reloaded.cv_settings.evidence_tags == ["backend", "cloud"]

    # MasterFacts PUT accepts optional certification url
    facts_res = client.get("/api/users/user-alpha/master-facts")
    assert facts_res.status_code == 200
    facts_payload = facts_res.json()
    facts_payload["certifications"] = [
        {
            "evidence_id": "EVIDENCE:CERT-VERIFY-01",
            "name": "Cloud Architecture Cert",
            "issuer": "Cloud Org",
            "date": "2025-05",
            "url": "https://verify.example.com/cert-01",
            "tags": ["backend"],
        }
    ]
    put_facts = client.put("/api/users/user-alpha/master-facts", json=facts_payload)
    assert put_facts.status_code == 200
    assert put_facts.json()["certifications"][0]["url"] == "https://verify.example.com/cert-01"
