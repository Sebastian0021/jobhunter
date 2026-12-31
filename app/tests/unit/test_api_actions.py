"""Tests for 1-click scoring, anti-hallucination CV PDF generation, Kanban, and SPA serving."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.backend.api.main import create_app
from app.backend.llm.hermes_client import HermesClient
from app.shared.config import EnvSettings, PiiSettings, RuntimeBundle
from app.shared.contracts import (
    JobOffer,
    MasterFacts,
    TailoredCvDraft,
    TailoredExperienceItem,
    TailoredSkillGroup,
    TailoredTextClaim,
    TrackProfile,
)
from app.shared.db import init_db, write_transaction
from app.tests.api_env import build_api_test_env


def _setup_env_with_jobs(tmp_path: Path) -> EnvSettings:
    env = build_api_test_env(tmp_path)
    conn = init_db(env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                """
                INSERT INTO jobs (
                    id, source_id, external_id, dedup_hash, title, company, url,
                    location, work_mode, salary_min, salary_max, currency,
                    description_raw, published_at, ingested_at
                )
                VALUES
                    (1, 'gob-json', 'ext-1', 'hash-1', 'Backend Engineer',
                     'Northstar Cloud', 'https://example.test/jobs/1', 'Remote', 'remote',
                     4500, 6000, 'USD', 'Python FastAPI SQLite distributed APIs.',
                     '2026-12-26T10:00:00Z', '2026-12-27T10:00:00Z'),
                    (2, 'imap-alerts', 'ext-2', 'hash-2', 'Front Desk Coordinator',
                     'Harbor Hotel', 'https://example.test/jobs/2', 'Montevideo', 'onsite',
                     42000, 52000, 'UYU', 'Reservation Systems and Shift Scheduling.',
                     '2026-12-26T12:00:00Z', '2026-12-27T11:00:00Z');
                """
            )
            conn.execute(
                """
                INSERT INTO job_matches (job_id, track_id, prefilter_passed)
                VALUES
                    (1, 'backend-systems', 1),
                    (2, 'hospitality-frontdesk', 1);
                """
            )
    finally:
        conn.close()
    return env


def test_one_click_single_and_batch_scoring(tmp_path: Path) -> None:
    env = _setup_env_with_jobs(tmp_path)
    client = TestClient(create_app(env))

    res = client.post("/api/jobs/1/tracks/backend-systems/score")
    assert res.status_code == 200
    body = res.json()
    assert body["job_id"] == 1
    assert body["track_id"] == "backend-systems"
    assert body["score_grade"] in {"A", "B", "C", "D", "F"}
    assert body["score_numeric"] is not None
    assert body["scored_at"] is not None

    # Job 2 is still pending until batch scoring runs
    batch_res = client.post("/api/scoring/run", json={"limit": 10})
    assert batch_res.status_code == 200
    assert batch_res.json() == {"scored_matches": 1}

    unknown = client.post("/api/jobs/1/tracks/nonexistent-track/score")
    assert unknown.status_code == 404


def test_one_click_prepare_renders_offline_pdf_without_leaking_pii_in_json(
    tmp_path: Path,
) -> None:
    env = _setup_env_with_jobs(tmp_path)
    # RenderCV validates emails strictly (reserved TLDs like .test are rejected)
    secret_email = "private.candidate.canary@example.com"
    pii = PiiSettings(
        _env_file=None,
        candidate_full_name="Alex Candidate",
        candidate_email=secret_email,
        candidate_location="Anywhere",
    )
    client = TestClient(create_app(env, pii=pii))

    prep = client.post("/api/jobs/1/tracks/backend-systems/prepare")
    assert prep.status_code == 200
    raw_json_text = prep.text
    assert secret_email not in raw_json_text
    assert "Alex Candidate" not in raw_json_text

    payload = prep.json()
    assert payload["application"]["status"] == "prepared"
    assert payload["application"]["has_cv_pdf"] is True
    assert payload["cv_download_url"] == "/api/jobs/1/tracks/backend-systems/cv.pdf"
    assert len(payload["evidence_ids_used"]) > 0
    assert payload["qa_warnings"] == []

    pdf_res = client.get(payload["cv_download_url"])
    assert pdf_res.status_code == 200
    assert pdf_res.headers["content-type"].startswith("application/pdf")
    assert pdf_res.content[:5] == b"%PDF-"


def test_prepare_blocks_hallucinated_cv_with_422_and_writes_no_pdf(tmp_path: Path) -> None:
    env = _setup_env_with_jobs(tmp_path)

    class HallucinatingHermesClient(HermesClient):
        def tailor_cv(
            self,
            offer: JobOffer,
            track: TrackProfile,
            master_facts: MasterFacts,
            **kwargs: object,
        ) -> TailoredCvDraft:
            _ = (offer, master_facts, kwargs)
            return TailoredCvDraft(
                track_id=track.track_id,
                headline="Principal Architect",
                summary=[
                    TailoredTextClaim(
                        evidence_id="EVIDENCE:SUMMARY-TECH-01",
                        text="Reach me at leaked@example.org — cut cloud costs by 99%.",
                    )
                ],
                experience=[
                    TailoredExperienceItem(
                        evidence_id="EVIDENCE:EXP-TECH-01",
                        organization="Northstar Ledger Labs",
                        role="Backend Engineer",
                        start_date="2022-03",
                        end_date="2025-01",
                        highlights=[],
                    )
                ],
                skills=[
                    TailoredSkillGroup(
                        evidence_id="EVIDENCE:SKILL-TECH-01",
                        category="Backend",
                        items=["Python", "Kubernetes"],
                    )
                ],
            )

    def _bad_factory(bundle: RuntimeBundle) -> HermesClient:
        return HallucinatingHermesClient(config=bundle.config.hermes)

    client = TestClient(create_app(env, client_factory=_bad_factory))
    res = client.post("/api/jobs/1/tracks/backend-systems/prepare")
    assert res.status_code == 422
    err = res.json()
    codes = {v["code"] for v in err["violations"]}
    assert "PII_LEAK_DETECTED" in codes

    expected_pdf = env.jobhunter_data_dir / "cvs" / "backend-systems" / "job_1_backend-systems.pdf"
    assert not expected_pdf.exists()


def test_kanban_application_update_stamps_applied_at_and_blocks_pdf_path_traversal(
    tmp_path: Path,
) -> None:
    env = _setup_env_with_jobs(tmp_path)
    outside_pdf = tmp_path / "outside_secret.pdf"
    outside_pdf.write_bytes(b"%PDF-1.7\n%outside\n")

    client = TestClient(create_app(env))

    shortlist_res = client.put(
        "/api/jobs/2/tracks/hospitality-frontdesk/application",
        json={"status": "shortlisted", "notes": "Check shift hours"},
    )
    assert shortlist_res.status_code == 200
    assert shortlist_res.json()["application"]["status"] == "shortlisted"
    assert shortlist_res.json()["application"]["applied_at"] is None

    apply_res = client.put(
        "/api/jobs/2/tracks/hospitality-frontdesk/application",
        json={
            "status": "applied",
            "notes": "Submitted via hotel portal",
            "form_answers": {"availability_note": "Immediate"},
        },
    )
    assert apply_res.status_code == 200
    app_data = apply_res.json()["application"]
    assert app_data["status"] == "applied"
    assert app_data["applied_at"] is not None
    assert app_data["notes"] == "Submitted via hotel portal"
    assert app_data["form_answers"] == {"availability_note": "Immediate"}

    # Tamper cv_pdf_path in SQLite to point outside data_dir and ensure API rejects download
    conn = init_db(env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                "UPDATE applications SET cv_pdf_path = ? WHERE job_id = 2 AND track_id = ?;",
                (str(outside_pdf), "hospitality-frontdesk"),
            )
    finally:
        conn.close()

    traversal_res = client.get("/api/jobs/2/tracks/hospitality-frontdesk/cv.pdf")
    assert traversal_res.status_code == 404


def test_spa_static_serving_and_api_404_isolation(tmp_path: Path) -> None:
    env = _setup_env_with_jobs(tmp_path)
    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text(
        "<!doctype html><title>job-hunter</title>", encoding="utf-8"
    )
    (assets_dir / "app.js").write_text("console.log('ready');", encoding="utf-8")
    secret_outside = tmp_path / "secret.txt"
    secret_outside.write_text("TOP_SECRET", encoding="utf-8")

    client = TestClient(create_app(env, frontend_dist_dir=dist_dir))

    root_res = client.get("/")
    assert root_res.status_code == 200
    assert "<title>job-hunter</title>" in root_res.text

    asset_res = client.get("/assets/app.js")
    assert asset_res.status_code == 200
    assert "console.log('ready');" in asset_res.text

    # Client-side SPA route falls back to index.html
    spa_route = client.get("/kanban")
    assert spa_route.status_code == 200
    assert "<title>job-hunter</title>" in spa_route.text

    # Unknown /api/* route returns 404 JSON, never index.html
    missing_api = client.get("/api/unknown-route")
    assert missing_api.status_code == 404
    assert missing_api.json()["detail"]

    # Path traversal attempt must not escape dist_dir
    escape_res = client.get("/../secret.txt")
    assert "TOP_SECRET" not in escape_res.text
