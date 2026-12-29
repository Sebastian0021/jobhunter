"""Unit and integration tests for per-user master_facts API and auto evidence_id assignment."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.backend.api.main import create_app
from app.hermes.profiles import (
    assign_missing_evidence_ids,
    save_app_config_yaml,
    save_master_facts_yaml,
    save_user_profile_yaml,
)
from app.shared.config import EnvSettings, load_master_facts
from app.shared.contracts import AppYamlConfig, HermesConfig, UserProfile


def _build_two_user_workspace(tmp_path: Path) -> EnvSettings:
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
        ingestors=[],
    )
    save_app_config_yaml(cfg.model_dump(mode="json"), config_path)

    user_a = UserProfile(user_id="user-a", display_name="Usuario A", cv_enabled=True)
    user_b = UserProfile(user_id="user-b", display_name="Usuario B", cv_enabled=False)
    save_user_profile_yaml(user_a.model_dump(mode="json"), users_dir, db_path=db_path)
    save_user_profile_yaml(user_b.model_dump(mode="json"), users_dir, db_path=db_path)

    facts_a = {
        "schema_version": 1,
        "summary_facts": [
            {
                "evidence_id": "EVIDENCE:SUMMARY-01",
                "statement": "Desarrollador backend orientado a APIs Python.",
                "tags": ["backend", "python"],
            }
        ],
        "experience": [
            {
                "evidence_id": "EVIDENCE:EXP-01",
                "organization": "Acme Cloud",
                "role": "Backend Engineer",
                "start_date": "2023-01",
                "end_date": "present",
                "location": "Remoto",
                "tags": ["python", "fastapi"],
                "highlights": [
                    {
                        "evidence_id": "EVIDENCE:EXP-01-H1",
                        "text": "Redujo la latencia p95 en 40%.",
                        "metrics": ["40%"],
                    }
                ],
            }
        ],
        "projects": [
            {
                "evidence_id": "EVIDENCE:PROJ-01",
                "name": "Telemetry Hub",
                "summary": "Colector de eventos en SQLite WAL.",
                "url": "https://github.com/example/telemetry-hub",
                "tags": ["sqlite", "python"],
                "highlights": [
                    {
                        "evidence_id": "EVIDENCE:PROJ-01-H1",
                        "text": "Procesa 10k eventos por minuto.",
                        "metrics": ["10k/min"],
                    }
                ],
            }
        ],
        "education": [],
        "skills": [
            {
                "evidence_id": "EVIDENCE:SKILL-01",
                "category": "Lenguajes",
                "items": ["Python", "TypeScript"],
                "tags": ["core"],
            }
        ],
        "certifications": [],
        "languages": [
            {
                "evidence_id": "EVIDENCE:LANG-01",
                "language": "Español",
                "proficiency": "Nativo",
            }
        ],
    }
    facts_b = {
        "schema_version": 1,
        "summary_facts": [
            {
                "evidence_id": "EVIDENCE:SUMMARY-01",
                "statement": "Diseñador visual especializado en identidad y packaging.",
                "tags": ["diseno"],
            }
        ],
        "experience": [],
        "projects": [],
        "education": [],
        "skills": [],
        "certifications": [],
        "languages": [],
    }
    save_master_facts_yaml(facts_a, users_dir / "user-a" / "master_facts.yaml")
    save_master_facts_yaml(facts_b, users_dir / "user-b" / "master_facts.yaml")

    return EnvSettings(
        _env_file=None,
        jobhunter_data_dir=data_dir,
        jobhunter_config_path=config_path,
        jobhunter_db_path=db_path,
        llm_provider="mock",
    )


def test_assign_missing_evidence_ids_preserves_existing_and_generates_unique() -> None:
    raw = {
        "schema_version": 1,
        "summary_facts": [
            {"evidence_id": "EVIDENCE:SUMMARY-02", "statement": "Existente", "tags": []},
            {"statement": "Nuevo sin clave", "tags": []},
            {"evidence_id": "   ", "statement": "Nuevo en blanco", "tags": []},
        ],
        "experience": [
            {
                "evidence_id": "EVIDENCE:EXP-01",
                "organization": "Org A",
                "role": "Dev",
                "start_date": "2022-01",
                "highlights": [
                    {"evidence_id": "EVIDENCE:EXP-01-H1", "text": "Logro 1", "metrics": []},
                    {"evidence_id": "", "text": "Logro 2 nuevo", "metrics": []},
                ],
            },
            {
                "evidence_id": "",
                "organization": "Org B",
                "role": "Lead",
                "start_date": "2024-01",
                "highlights": [
                    {"text": "Logro nuevo en exp nueva", "metrics": []},
                ],
            },
        ],
        "projects": [
            {
                "name": "Proyecto Nuevo",
                "summary": "Demo",
                "highlights": [{"text": "Feature clave"}],
            }
        ],
        "education": [{"institution": "UNL", "degree": "Licenciatura"}],
        "skills": [{"evidence_id": "", "category": "Cloud", "items": ["Docker"]}],
        "certifications": [{"name": "AWS SAA"}],
        "languages": [{"language": "Inglés", "proficiency": "B2"}],
    }

    assigned = assign_missing_evidence_ids(raw)

    assert assigned["summary_facts"][0]["evidence_id"] == "EVIDENCE:SUMMARY-02"
    assert assigned["summary_facts"][1]["evidence_id"] == "EVIDENCE:SUMMARY-01"
    assert assigned["summary_facts"][2]["evidence_id"] == "EVIDENCE:SUMMARY-03"

    assert assigned["experience"][0]["evidence_id"] == "EVIDENCE:EXP-01"
    assert assigned["experience"][0]["highlights"][0]["evidence_id"] == "EVIDENCE:EXP-01-H1"
    assert assigned["experience"][0]["highlights"][1]["evidence_id"] == "EVIDENCE:EXP-01-H2"
    assert assigned["experience"][1]["evidence_id"] == "EVIDENCE:EXP-02"
    assert assigned["experience"][1]["highlights"][0]["evidence_id"] == "EVIDENCE:EXP-02-H1"

    assert assigned["projects"][0]["evidence_id"] == "EVIDENCE:PROJ-01"
    assert assigned["projects"][0]["highlights"][0]["evidence_id"] == "EVIDENCE:PROJ-01-H1"
    assert assigned["education"][0]["evidence_id"] == "EVIDENCE:EDU-01"
    assert assigned["skills"][0]["evidence_id"] == "EVIDENCE:SKILL-01"
    assert assigned["certifications"][0]["evidence_id"] == "EVIDENCE:CERT-01"
    assert assigned["languages"][0]["evidence_id"] == "EVIDENCE:LANG-01"


def test_get_master_facts_is_isolated_between_users(tmp_path: Path) -> None:
    env = _build_two_user_workspace(tmp_path)
    client = TestClient(create_app(env))

    res_a = client.get("/api/users/user-a/master-facts")
    res_b = client.get("/api/users/user-b/master-facts")
    res_missing = client.get("/api/users/nonexistent/master-facts")

    assert res_a.status_code == 200
    assert res_b.status_code == 200
    assert res_missing.status_code == 404

    body_a = res_a.json()
    body_b = res_b.json()
    assert body_a["summary_facts"][0]["statement"].startswith("Desarrollador backend")
    assert len(body_a["experience"]) == 1
    assert len(body_a["projects"]) == 1
    assert body_b["summary_facts"][0]["statement"].startswith("Diseñador visual")
    assert body_b["experience"] == []
    assert body_b["projects"] == []


def test_put_master_facts_assigns_ids_persists_yaml_and_preserves_existing(tmp_path: Path) -> None:
    env = _build_two_user_workspace(tmp_path)
    client = TestClient(create_app(env))

    current = client.get("/api/users/user-a/master-facts").json()
    # Edit existing experience text keeping its evidence_id intact
    current["experience"][0]["role"] = "Senior Backend Engineer"
    current["experience"][0]["highlights"].append(
        {"evidence_id": "", "text": "Automatizó CI/CD en GitHub Actions.", "metrics": ["100%"]}
    )
    # Add brand new experience and project without evidence_id
    current["experience"].append(
        {
            "organization": "Nueva Startup",
            "role": "Platform Developer",
            "start_date": "2025-01",
            "end_date": "present",
            "location": "Remoto",
            "tags": ["docker"],
            "highlights": [{"text": "Diseñó pipeline SQLite WAL.", "metrics": []}],
        }
    )
    current["projects"].append(
        {
            "evidence_id": "",
            "name": "Job Hunter",
            "summary": "Plataforma personal self-hosted.",
            "url": "https://example.com/job-hunter",
            "tags": ["react", "fastapi"],
            "highlights": [{"evidence_id": "", "text": "Scoring léxico determinista."}],
        }
    )

    put_res = client.put("/api/users/user-a/master-facts", json=current)
    assert put_res.status_code == 200, put_res.text
    saved = put_res.json()

    # Existing IDs preserved verbatim
    assert saved["summary_facts"][0]["evidence_id"] == "EVIDENCE:SUMMARY-01"
    assert saved["experience"][0]["evidence_id"] == "EVIDENCE:EXP-01"
    assert saved["experience"][0]["role"] == "Senior Backend Engineer"
    assert saved["experience"][0]["highlights"][0]["evidence_id"] == "EVIDENCE:EXP-01-H1"
    assert saved["projects"][0]["evidence_id"] == "EVIDENCE:PROJ-01"
    assert saved["projects"][0]["highlights"][0]["evidence_id"] == "EVIDENCE:PROJ-01-H1"

    # New IDs generated and unique
    assert saved["experience"][0]["highlights"][1]["evidence_id"] == "EVIDENCE:EXP-01-H2"
    assert saved["experience"][1]["evidence_id"] == "EVIDENCE:EXP-02"
    assert saved["experience"][1]["highlights"][0]["evidence_id"] == "EVIDENCE:EXP-02-H1"
    assert saved["projects"][1]["evidence_id"] == "EVIDENCE:PROJ-02"
    assert saved["projects"][1]["highlights"][0]["evidence_id"] == "EVIDENCE:PROJ-02-H1"

    # Persisted on disk in data/users/user-a/master_facts.yaml without affecting user-b
    disk_a = load_master_facts(env.jobhunter_data_dir / "users" / "user-a" / "master_facts.yaml")
    disk_b = load_master_facts(env.jobhunter_data_dir / "users" / "user-b" / "master_facts.yaml")
    assert len(disk_a.experience) == 2
    assert len(disk_a.projects) == 2
    assert disk_a.experience[0].role == "Senior Backend Engineer"
    assert len(disk_b.experience) == 0


def test_put_master_facts_rejects_email_and_phone_pii_with_422(tmp_path: Path) -> None:
    env = _build_two_user_workspace(tmp_path)
    client = TestClient(create_app(env))

    base = client.get("/api/users/user-a/master-facts").json()

    with_email = {
        **base,
        "summary_facts": [
            {
                "evidence_id": "EVIDENCE:SUMMARY-01",
                "statement": "Contacto directo: persona@example.com",
                "tags": [],
            }
        ],
    }
    res_email = client.put("/api/users/user-a/master-facts", json=with_email)
    assert res_email.status_code == 422
    assert "email" in res_email.json()["detail"].lower()

    with_phone = {
        **base,
        "projects": [
            {
                "evidence_id": "",
                "name": "Portfolio",
                "summary": "Llamar al +54 9 11 4567 8901 para consultas",
                "url": "",
                "tags": [],
                "highlights": [],
            }
        ],
    }
    res_phone = client.put("/api/users/user-a/master-facts", json=with_phone)
    assert res_phone.status_code == 422
    assert "phone" in res_phone.json()["detail"].lower()

    # Original file on disk remains untouched
    disk_a = load_master_facts(env.jobhunter_data_dir / "users" / "user-a" / "master_facts.yaml")
    assert disk_a.summary_facts[0].statement.startswith("Desarrollador backend")
