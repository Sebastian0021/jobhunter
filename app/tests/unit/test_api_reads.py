"""Unit and integration tests for FastAPI read endpoints and scraper health."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from app.backend.api.main import create_app
from app.backend.pipeline import sync_tracks_to_db
from app.shared.config import EnvSettings, load_runtime_bundle
from app.shared.db import init_db, write_transaction

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


def _make_blank_env(tmp_path: Path) -> EnvSettings:
    data_dir = tmp_path / "data"
    tracks_dir = data_dir / "profiles" / "tracks"
    tracks_dir.mkdir(parents=True, exist_ok=True)
    config_path = data_dir / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "app": {
                    "data_dir": str(data_dir),
                    "tracks_dir": str(tracks_dir),
                    "master_facts_path": str(data_dir / "profiles" / "master_facts.yaml"),
                },
                "hermes": {"provider": "mock"},
                "ingestors": [
                    {"id": "gob-json", "type": "json_api", "enabled": True, "params": {}},
                    {"id": "imap-alerts", "type": "imap_eml", "enabled": False, "params": {}},
                ],
            }
        ),
        encoding="utf-8",
    )
    return EnvSettings(
        _env_file=None,
        jobhunter_data_dir=data_dir,
        jobhunter_config_path=config_path,
        jobhunter_db_path=data_dir / "jobs.sqlite",
        llm_provider="mock",
    )


def _make_populated_env(tmp_path: Path) -> EnvSettings:
    data_dir = tmp_path / "data"
    profiles_dir = data_dir / "profiles"
    tracks_dir = profiles_dir / "tracks"
    tracks_dir.mkdir(parents=True, exist_ok=True)

    shutil.copy2(
        FIXTURES_DIR / "profiles" / "master_facts.yaml",
        profiles_dir / "master_facts.yaml",
    )
    for track_yaml in (FIXTURES_DIR / "profiles" / "tracks").glob("*.yaml"):
        shutil.copy2(track_yaml, tracks_dir / track_yaml.name)

    config_path = data_dir / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "app": {
                    "data_dir": str(data_dir),
                    "tracks_dir": str(tracks_dir),
                    "master_facts_path": str(profiles_dir / "master_facts.yaml"),
                },
                "hermes": {"provider": "mock"},
                "ingestors": [
                    {"id": "gob-json", "type": "json_api", "enabled": True, "params": {}},
                    {"id": "imap-alerts", "type": "imap_eml", "enabled": True, "params": {}},
                ],
            }
        ),
        encoding="utf-8",
    )
    env = EnvSettings(
        _env_file=None,
        jobhunter_data_dir=data_dir,
        jobhunter_config_path=config_path,
        jobhunter_db_path=data_dir / "jobs.sqlite",
        llm_provider="mock",
    )
    bundle = load_runtime_bundle(env)
    conn = init_db(env.jobhunter_db_path)
    try:
        sync_tracks_to_db(conn, bundle.tracks)
        with write_transaction(conn):
            conn.execute(
                """
                INSERT INTO jobs (
                    id, source_id, external_id, dedup_hash, title, company, url,
                    location, work_mode, salary_min, salary_max, currency,
                    description_raw, published_at, ingested_at
                )
                VALUES
                    (1, 'gob-json', 'ext-1', 'hash-1', 'Senior Python Backend Engineer',
                     'Northstar Cloud', 'https://example.test/jobs/1', 'Remote', 'remote',
                     4500, 6000, 'USD', 'Python FastAPI SQLite distributed backend services.',
                     '2026-12-26T10:00:00Z', '2026-12-27T10:00:00Z'),
                    (2, 'imap-alerts', 'ext-2', 'hash-2', 'Front Desk Coordinator',
                     'Harbor Hotel', 'https://example.test/jobs/2', 'Montevideo', 'onsite',
                     42000, 52000, 'UYU', 'Reservation systems, shift scheduling, guest check-ins.',
                     '2026-12-26T12:00:00Z', '2026-12-27T11:00:00Z'),
                    (3, 'gob-json', 'ext-3', 'hash-3', 'Unmatched COBOL Role',
                     'Legacy Corp', 'https://example.test/jobs/3', 'Onsite', 'onsite',
                     NULL, NULL, NULL, 'Mainframe JCL maintenance.',
                     NULL, '2026-12-27T09:00:00Z');
                """
            )
            conn.execute(
                """
                INSERT INTO job_matches (
                    job_id, track_id, prefilter_passed, score_grade, score_numeric,
                    ats_keywords_matched_json, ats_keywords_missing_json, rationale, scored_at
                )
                VALUES
                    (1, 'backend-systems', 1, 'A', 91.5, '["Python", "FastAPI", "SQLite"]',
                     '[]', 'Strong backend fit.', '2026-12-27T10:05:00Z'),
                    (3, 'backend-systems', 0, NULL, NULL, '[]', '["Python"]',
                     'Missing required keywords.', NULL),
                    (2, 'hospitality-frontdesk', 1, NULL, NULL, '["Reservation Systems"]',
                     '[]', 'Passed lexical prefilter.', NULL);
                """
            )
            pdf_file = data_dir / "cvs" / "backend-systems" / "job_1_backend-systems.pdf"
            pdf_file.parent.mkdir(parents=True, exist_ok=True)
            pdf_file.write_bytes(b"%PDF-1.7\n%mock\n")
            conn.execute(
                """
                INSERT INTO applications (
                    job_id, track_id, status, cv_pdf_path, form_answers_json, notes, updated_at
                )
                VALUES (
                    1, 'backend-systems', 'prepared', ?, ?, 'Ready to submit',
                    '2026-12-27T10:10:00Z'
                );
                """,
                (
                    str(pdf_file),
                    json.dumps({"introduction": "Backend engineer experienced with FastAPI."}),
                ),
            )
            conn.execute(
                """
                INSERT INTO scraper_runs (
                    ingestor_id, status, started_at, finished_at, items_fetched, items_new
                )
                VALUES (
                    'gob-json', 'success', '2026-12-27T09:59:00Z', '2026-12-27T10:00:00Z', 12, 2
                );
                """
            )
    finally:
        conn.close()
    return env


def test_blank_first_run_returns_empty_tracks_and_idle_health(tmp_path: Path) -> None:
    env = _make_blank_env(tmp_path)
    client = TestClient(create_app(env))

    live = client.get("/health")
    assert live.status_code == 200
    assert live.json() == {"status": "ok"}

    tracks_res = client.get("/api/tracks")
    assert tracks_res.status_code == 200
    assert tracks_res.json() == {"tracks": []}

    jobs_res = client.get("/api/jobs")
    assert jobs_res.status_code == 200
    assert jobs_res.json() == {"total": 0, "items": []}

    apps_res = client.get("/api/applications")
    assert apps_res.status_code == 200
    assert apps_res.json() == {"total": 0, "items": []}

    health_res = client.get("/health/scrapers")
    assert health_res.status_code == 200
    body = health_res.json()
    assert body["status"] == "idle"
    assert body["healthy"] is True
    assert body["active_tracks"] == 0
    assert body["total_jobs"] == 0
    assert [i["ingestor_id"] for i in body["ingestors"]] == ["gob-json", "imap-alerts"]


def test_dynamic_tracks_and_filtered_jobs_preserve_profile_isolation(tmp_path: Path) -> None:
    env = _make_populated_env(tmp_path)
    client = TestClient(create_app(env))

    tracks_res = client.get("/api/tracks")
    assert tracks_res.status_code == 200
    tracks = {t["track_id"]: t for t in tracks_res.json()["tracks"]}
    assert set(tracks) == {"backend-systems", "hospitality-frontdesk"}
    assert tracks["backend-systems"]["matched_jobs_count"] == 1
    assert tracks["backend-systems"]["scored_jobs_count"] == 1
    assert tracks["backend-systems"]["pending_score_count"] == 0
    assert tracks["backend-systems"]["applications_count"] == 1
    assert tracks["hospitality-frontdesk"]["matched_jobs_count"] == 1
    assert tracks["hospitality-frontdesk"]["pending_score_count"] == 1

    # Default prefilter_only=True hides job 3 for backend-systems
    backend_jobs = client.get("/api/jobs", params={"track_id": "backend-systems"})
    assert backend_jobs.status_code == 200
    items = backend_jobs.json()["items"]
    assert len(items) == 1
    assert items[0]["job"]["title"] == "Senior Python Backend Engineer"
    assert items[0]["match"]["score_grade"] == "A"
    assert items[0]["application"]["status"] == "prepared"
    assert items[0]["application"]["has_cv_pdf"] is True
    assert items[0]["application"]["cv_download_url"] == "/api/jobs/1/tracks/backend-systems/cv.pdf"
    # Never expose raw filesystem path in JSON payloads
    assert "cv_pdf_path" not in items[0]["application"]

    # Including prefilter failures returns both job 1 and job 3
    all_backend = client.get(
        "/api/jobs",
        params={"track_id": "backend-systems", "prefilter_only": "false"},
    )
    assert all_backend.status_code == 200
    assert all_backend.json()["total"] == 2

    # Search filter works across title/company
    hosp_jobs = client.get(
        "/api/jobs",
        params={"track_id": "hospitality-frontdesk", "search": "Harbor"},
    )
    assert hosp_jobs.status_code == 200
    assert hosp_jobs.json()["total"] == 1
    assert hosp_jobs.json()["items"][0]["job"]["company"] == "Harbor Hotel"


def test_job_detail_and_applications_list(tmp_path: Path) -> None:
    env = _make_populated_env(tmp_path)
    client = TestClient(create_app(env))

    detail = client.get("/api/jobs/1")
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["job"]["id"] == 1
    assert "FastAPI" in payload["description_raw"]
    assert len(payload["matches"]) == 1
    assert payload["matches"][0]["track_id"] == "backend-systems"
    assert len(payload["applications"]) == 1
    assert payload["applications"][0]["form_answers"]["introduction"].startswith("Backend")

    missing = client.get("/api/jobs/9999")
    assert missing.status_code == 404

    apps = client.get("/api/applications", params={"track_id": "backend-systems"})
    assert apps.status_code == 200
    app_items = apps.json()["items"]
    assert len(app_items) == 1
    assert app_items[0]["job"]["company"] == "Northstar Cloud"
    assert app_items[0]["application"]["status"] == "prepared"


def test_scraper_health_reports_degraded_and_strict_503_on_enabled_error(tmp_path: Path) -> None:
    env = _make_populated_env(tmp_path)
    conn = init_db(env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                """
                INSERT INTO scraper_runs (
                    ingestor_id, status, started_at, finished_at, error_message
                )
                VALUES (
                    'imap-alerts', 'error', '2026-12-27T11:30:00Z', '2026-12-27T11:30:05Z',
                    'IMAP timeout'
                );
                """
            )
    finally:
        conn.close()

    client = TestClient(create_app(env))

    res_default = client.get("/health/scrapers")
    assert res_default.status_code == 200
    body = res_default.json()
    assert body["status"] == "degraded"
    assert body["healthy"] is False
    imap_item = next(i for i in body["ingestors"] if i["ingestor_id"] == "imap-alerts")
    assert imap_item["last_status"] == "error"
    assert imap_item["consecutive_errors"] == 1
    assert imap_item["error_message"] == "IMAP timeout"

    res_strict = client.get("/health/scrapers", params={"strict": "true"})
    assert res_strict.status_code == 503
    assert res_strict.json()["healthy"] is False
