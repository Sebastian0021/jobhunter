"""TDD tests for Fase 8.2 Task 1: filters, is_new, track color, exclusions, and URL hydration."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from app.backend.api.main import create_app
from app.backend.cv_engine.qa_cv_gate import validate_tailored_cv
from app.backend.cv_engine.rendercv_runner import (
    build_rendercv_yaml_dict,
    render_validated_cv_pdf,
)
from app.backend.llm.hermes_client import filter_facts_for_track
from app.hermes.profiles import (
    save_app_config_yaml,
    save_master_facts_yaml,
    save_track_profile_yaml,
    save_user_profile_yaml,
)
from app.shared.config import EnvSettings, PiiSettings
from app.shared.contracts import (
    AppYamlConfig,
    CertificationEntry,
    CvSettings,
    EducationEntry,
    ExperienceEntry,
    ExperienceHighlight,
    HermesConfig,
    IngestorConfig,
    LanguageEntry,
    MasterFacts,
    ProjectEntry,
    SkillGroup,
    SummaryFact,
    TailoredCertificationItem,
    TailoredCvDraft,
    TailoredEducationItem,
    TailoredExperienceItem,
    TailoredLanguageItem,
    TailoredProjectItem,
    TailoredSkillGroup,
    TailoredTextClaim,
    TrackProfile,
    UserProfile,
)
from app.shared.db import init_db, write_transaction


def _rich_master_facts() -> MasterFacts:
    return MasterFacts(
        summary_facts=[
            SummaryFact(
                evidence_id="EVIDENCE:SUM-01",
                statement="Backend engineer building reliable Python APIs.",
                tags=["tech"],
            ),
            SummaryFact(
                evidence_id="EVIDENCE:SUM-02",
                statement="Electronics enthusiast designing embedded boards.",
                tags=["hardware"],
            ),
        ],
        experience=[
            ExperienceEntry(
                evidence_id="EVIDENCE:EXP-01",
                organization="Northstar Labs",
                role="Backend Engineer",
                start_date="2022-01",
                end_date="present",
                location="Remote",
                tags=["tech"],
                highlights=[
                    ExperienceHighlight(
                        evidence_id="EVIDENCE:EXP-01-H1",
                        text="Cut p95 latency by 30% in Python APIs.",
                        metrics=["30%"],
                    )
                ],
            ),
            ExperienceEntry(
                evidence_id="EVIDENCE:EXP-02",
                organization="Circuit Workshop",
                role="PCB Technician",
                start_date="2020-01",
                end_date="2021-12",
                location="Montevideo",
                tags=["hardware"],
                highlights=[
                    ExperienceHighlight(
                        evidence_id="EVIDENCE:EXP-02-H1",
                        text="Assembled 50+ prototype boards.",
                        metrics=["50+"],
                    )
                ],
            ),
        ],
        education=[
            EducationEntry(
                evidence_id="EVIDENCE:EDU-01",
                institution="State University",
                degree="BSc",
                area="Computer Science",
                start_date="2018-03",
                end_date="2022-12",
                tags=["tech"],
            ),
            EducationEntry(
                evidence_id="EVIDENCE:EDU-02",
                institution="Tech Institute",
                degree="Diploma",
                area="Industrial Electronics",
                start_date="2016-03",
                end_date="2017-12",
                tags=["hardware"],
            ),
        ],
        skills=[
            SkillGroup(
                evidence_id="EVIDENCE:SKILL-01",
                category="Backend",
                items=["Python", "FastAPI", "SQLite"],
                tags=["tech"],
            ),
            SkillGroup(
                evidence_id="EVIDENCE:SKILL-02",
                category="Electronics",
                items=["KiCad", "Oscilloscope"],
                tags=["hardware"],
            ),
        ],
        certifications=[
            CertificationEntry(
                evidence_id="EVIDENCE:CERT-01",
                name="AWS Cloud Practitioner",
                issuer="Amazon Web Services",
                date="2024-05",
                url="https://certs.example.test/aws-cp",
                tags=["tech"],
            ),
            CertificationEntry(
                evidence_id="EVIDENCE:CERT-02",
                name="IPC Soldering Certified",
                issuer="IPC",
                date="2021-04",
                url="https://certs.example.test/ipc",
                tags=["hardware"],
            ),
        ],
        languages=[
            LanguageEntry(
                evidence_id="EVIDENCE:LANG-01",
                language="Spanish",
                proficiency="Native",
            ),
            LanguageEntry(
                evidence_id="EVIDENCE:LANG-02",
                language="German",
                proficiency="Basic",
            ),
        ],
        projects=[
            ProjectEntry(
                evidence_id="EVIDENCE:PROJ-01",
                name="JobHunter Engine",
                summary="Self-hosted job search pipeline with FastAPI.",
                url="https://github.com/example/jobhunter",
                tags=["tech"],
                highlights=[
                    ExperienceHighlight(
                        evidence_id="EVIDENCE:PROJ-01-H1",
                        text="Indexed 500+ daily offers using SQLite WAL.",
                        metrics=["500+"],
                    )
                ],
            ),
            ProjectEntry(
                evidence_id="EVIDENCE:PROJ-02",
                name="Solar MPPT Board",
                summary="Custom DC-DC power controller.",
                url="https://github.com/example/solar-mppt",
                tags=["hardware"],
                highlights=[],
            ),
        ],
    )


def _setup_multiuser_env(tmp_path: Path) -> tuple[EnvSettings, TestClient]:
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
            "tracks_dir": str(data_dir / "profiles" / "tracks"),
            "master_facts_path": str(data_dir / "profiles" / "master_facts.yaml"),
        },
        hermes=HermesConfig(provider="mock"),
        ingestors=[IngestorConfig(id="portal-a", type="json_api", enabled=True, params={})],
    )
    save_app_config_yaml(cfg.model_dump(mode="json"), config_path)

    user = UserProfile(user_id="alice", display_name="Alice")
    save_user_profile_yaml(user.model_dump(mode="json"), users_dir, db_path=db_path)

    user_dir = users_dir / "alice"
    facts = _rich_master_facts()
    save_master_facts_yaml(facts.model_dump(mode="json"), user_dir / "master_facts.yaml")

    track = TrackProfile(
        track_id="backend-py",
        display_name="Backend Python",
        enabled=True,
        is_default=True,
        search_queries=["python"],
        target_roles=["Backend Engineer"],
        ingestors=["portal-a"],
        cv_settings=CvSettings(theme="engineeringresumes", locale="es", evidence_tags=[]),
    )
    save_track_profile_yaml(
        track.model_dump(mode="json"),
        user_dir / "tracks",
        db_path=db_path,
        user_id="alice",
    )

    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=config_path,
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="mock",
    )
    return env, TestClient(create_app(env=env))


def test_exclude_applied_hides_applied_and_closed_with_exact_total_with_and_without_track(
    tmp_path: Path,
) -> None:
    env, client = _setup_multiuser_env(tmp_path)
    statuses: list[tuple[int, str | None]] = [
        (1, None),
        (2, "new"),
        (3, "shortlisted"),
        (4, "prepared"),
        (5, "applied"),
        (6, "replied"),
        (7, "interview"),
        (8, "offer"),
        (9, "rejected"),
        (10, "archived"),
    ]
    conn = init_db(env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            for job_id, app_status in statuses:
                conn.execute(
                    """
                    INSERT INTO jobs (
                        id, source_id, external_id, dedup_hash, title, company, url,
                        description_raw, published_at, ingested_at
                    )
                    VALUES (?, 'portal-a', ?, ?, ?, 'Acme', ?, 'Python API role',
                            '2026-12-30T10:00:00Z', '2026-12-30T10:05:00Z');
                    """,
                    (
                        job_id,
                        f"ext-{job_id}",
                        f"hash-{job_id}",
                        f"Backend Role #{job_id}",
                        f"https://example.test/jobs/{job_id}",
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO job_matches
                        (user_id, job_id, track_id, prefilter_passed, lexical_score)
                    VALUES ('alice', ?, 'backend-py', 1, 50.0);
                    """,
                    (job_id,),
                )
                if app_status is not None:
                    conn.execute(
                        """
                        INSERT INTO applications (user_id, job_id, track_id, status, updated_at)
                        VALUES ('alice', ?, 'backend-py', ?, '2026-12-30T10:10:00Z');
                        """,
                        (job_id, app_status),
                    )
    finally:
        conn.close()

    # Default (omitted) and exclude_applied=false keep all 10
    res_default = client.get("/api/users/alice/jobs", params={"track_id": "backend-py"})
    assert res_default.status_code == 200
    assert res_default.json()["total"] == 10
    assert len(res_default.json()["items"]) == 10

    res_false = client.get(
        "/api/users/alice/jobs",
        params={"track_id": "backend-py", "exclude_applied": "false"},
    )
    assert res_false.status_code == 200
    assert res_false.json()["total"] == 10
    assert len(res_false.json()["items"]) == 10

    # exclude_applied=true WITH track_id keeps only NULL|new|shortlisted|prepared (jobs 1..4)
    res_with_track = client.get(
        "/api/users/alice/jobs",
        params={"track_id": "backend-py", "exclude_applied": "true"},
    )
    assert res_with_track.status_code == 200
    body_with_track = res_with_track.json()
    ids_with_track = sorted(item["job"]["id"] for item in body_with_track["items"])
    assert ids_with_track == [1, 2, 3, 4]
    assert body_with_track["total"] == len(body_with_track["items"]) == 4

    # exclude_applied=true WITHOUT track_id also keeps only jobs 1..4 and exact total
    res_no_track = client.get(
        "/api/users/alice/jobs",
        params={"exclude_applied": "true"},
    )
    assert res_no_track.status_code == 200
    body_no_track = res_no_track.json()
    ids_no_track = sorted(item["job"]["id"] for item in body_no_track["items"])
    assert ids_no_track == [1, 2, 3, 4]
    assert body_no_track["total"] == len(body_no_track["items"]) == 4

    # Explicit application_status overrides exclude_applied=true
    res_explicit_applied = client.get(
        "/api/users/alice/jobs",
        params={
            "track_id": "backend-py",
            "exclude_applied": "true",
            "application_status": "applied",
        },
    )
    assert res_explicit_applied.status_code == 200
    assert [item["job"]["id"] for item in res_explicit_applied.json()["items"]] == [5]
    assert res_explicit_applied.json()["total"] == 1


def test_is_new_uses_latest_user_scraper_run_and_excludes_non_new_applications(
    tmp_path: Path,
) -> None:
    env, client = _setup_multiuser_env(tmp_path)
    conn = init_db(env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            # Previous run at 08:00, latest run for alice at 12:00, another user's run at 14:00
            conn.execute(
                """
                INSERT INTO scraper_runs (user_id, ingestor_id, status, started_at, finished_at)
                VALUES
                    ('alice', 'portal-a', 'success',
                     '2026-12-30T08:00:00Z', '2026-12-30T08:01:00Z'),
                    ('alice', 'portal-a', 'success',
                     '2026-12-30T12:00:00Z', '2026-12-30T12:02:00Z'),
                    ('bob', 'portal-a', 'success',
                     '2026-12-30T14:00:00Z', '2026-12-30T14:01:00Z');
                """
            )
            jobs_spec = [
                # (id, ingested_at, app_status)
                (1, "2026-12-30T12:01:00Z", None),  # latest run, untouched -> True
                (2, "2026-12-30T12:01:30Z", "new"),  # latest run, explicit new -> True
                (3, "2026-12-30T12:01:40Z", "shortlisted"),  # latest run, saved -> False
                (4, "2026-12-30T12:01:50Z", "applied"),  # latest run, applied -> False
                (5, "2026-12-30T08:00:30Z", None),  # older run, untouched -> False
            ]
            for job_id, ingested_at, app_status in jobs_spec:
                conn.execute(
                    """
                    INSERT INTO jobs (
                        id, source_id, external_id, dedup_hash, title, company, url,
                        description_raw, published_at, ingested_at
                    )
                    VALUES (?, 'portal-a', ?, ?, ?, 'Acme', ?, 'Python', ?, ?);
                    """,
                    (
                        job_id,
                        f"ext-{job_id}",
                        f"hash-{job_id}",
                        f"Job {job_id}",
                        f"https://example.test/j/{job_id}",
                        ingested_at,
                        ingested_at,
                    ),
                )
                conn.execute(
                    "INSERT INTO job_matches (user_id, job_id, track_id, prefilter_passed) "
                    "VALUES ('alice', ?, 'backend-py', 1);",
                    (job_id,),
                )
                if app_status is not None:
                    conn.execute(
                        "INSERT INTO applications (user_id, job_id, track_id, status, updated_at) "
                        "VALUES ('alice', ?, 'backend-py', ?, ?);",
                        (job_id, app_status, ingested_at),
                    )
    finally:
        conn.close()

    res_track = client.get("/api/users/alice/jobs", params={"track_id": "backend-py"})
    assert res_track.status_code == 200
    by_id = {item["job"]["id"]: item["is_new"] for item in res_track.json()["items"]}
    assert by_id == {1: True, 2: True, 3: False, 4: False, 5: False}

    # Same semantics without track_id
    res_no_track = client.get("/api/users/alice/jobs")
    assert res_no_track.status_code == 200
    by_id_no_track = {item["job"]["id"]: item["is_new"] for item in res_no_track.json()["items"]}
    assert by_id_no_track == {1: True, 2: True, 3: False, 4: False, 5: False}


def test_is_new_falls_back_to_24h_when_user_has_no_scraper_runs(tmp_path: Path) -> None:
    env, client = _setup_multiuser_env(tmp_path)
    now = datetime.now(UTC)
    recent_iso = (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    old_iso = (now - timedelta(hours=48)).isoformat().replace("+00:00", "Z")

    conn = init_db(env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            for job_id, ingested_at, app_status in (
                (1, recent_iso, None),
                (2, recent_iso, "shortlisted"),
                (3, old_iso, None),
            ):
                conn.execute(
                    """
                    INSERT INTO jobs (
                        id, source_id, external_id, dedup_hash, title, company, url,
                        description_raw, published_at, ingested_at
                    )
                    VALUES (?, 'portal-a', ?, ?, ?, 'Acme', ?, 'Python', ?, ?);
                    """,
                    (
                        job_id,
                        f"ext-fb-{job_id}",
                        f"hash-fb-{job_id}",
                        f"Job {job_id}",
                        f"https://example.test/fb/{job_id}",
                        ingested_at,
                        ingested_at,
                    ),
                )
                conn.execute(
                    "INSERT INTO job_matches (user_id, job_id, track_id, prefilter_passed) "
                    "VALUES ('alice', ?, 'backend-py', 1);",
                    (job_id,),
                )
                if app_status is not None:
                    conn.execute(
                        "INSERT INTO applications (user_id, job_id, track_id, status, updated_at) "
                        "VALUES ('alice', ?, 'backend-py', ?, ?);",
                        (job_id, app_status, ingested_at),
                    )
    finally:
        conn.close()

    res = client.get("/api/users/alice/jobs", params={"track_id": "backend-py"})
    assert res.status_code == 200
    by_id = {item["job"]["id"]: item["is_new"] for item in res.json()["items"]}
    assert by_id == {1: True, 2: False, 3: False}


def test_filter_facts_for_track_excludes_ids_across_all_sections_even_when_tags_empty() -> None:
    facts = _rich_master_facts()
    track = TrackProfile(
        track_id="all-career-minus-hardware",
        display_name="General Backend",
        enabled=True,
        cv_settings=CvSettings(
            evidence_tags=[],  # "Usar toda Mi Carrera"
            excluded_evidence_ids=[
                "EVIDENCE:SUM-02",
                "EVIDENCE:EXP-02",
                "EVIDENCE:EDU-02",
                "EVIDENCE:SKILL-02",
                "EVIDENCE:CERT-02",
                "EVIDENCE:LANG-02",
                "EVIDENCE:PROJ-02",
            ],
        ),
    )

    scoped = filter_facts_for_track(facts, track)
    assert [i.evidence_id for i in scoped.summary_facts] == ["EVIDENCE:SUM-01"]
    assert [i.evidence_id for i in scoped.experience] == ["EVIDENCE:EXP-01"]
    assert [i.evidence_id for i in scoped.education] == ["EVIDENCE:EDU-01"]
    assert [i.evidence_id for i in scoped.skills] == ["EVIDENCE:SKILL-01"]
    assert [i.evidence_id for i in scoped.certifications] == ["EVIDENCE:CERT-01"]
    assert [i.evidence_id for i in scoped.languages] == ["EVIDENCE:LANG-01"]
    assert [i.evidence_id for i in scoped.projects] == ["EVIDENCE:PROJ-01"]

    # Also applies together with evidence_tags
    tagged_track = track.model_copy(
        update={
            "cv_settings": CvSettings(
                evidence_tags=["tech"],
                excluded_evidence_ids=["EVIDENCE:PROJ-01", "EVIDENCE:CERT-01"],
            )
        }
    )
    scoped_tagged = filter_facts_for_track(facts, tagged_track)
    assert scoped_tagged.projects == []
    assert scoped_tagged.certifications == []
    assert [i.evidence_id for i in scoped_tagged.experience] == ["EVIDENCE:EXP-01"]


def test_qa_cv_gate_emits_excluded_evidence_in_spanish_for_excluded_ids() -> None:
    facts = _rich_master_facts()
    track = TrackProfile(
        track_id="backend-py",
        display_name="Backend Python",
        enabled=True,
        cv_settings=CvSettings(
            evidence_tags=[],
            excluded_evidence_ids=[
                "EVIDENCE:SUM-02",
                "EVIDENCE:EXP-02",
                "EVIDENCE:PROJ-02",
                "EVIDENCE:EDU-02",
                "EVIDENCE:SKILL-02",
                "EVIDENCE:CERT-02",
                "EVIDENCE:LANG-02",
            ],
        ),
    )
    draft = TailoredCvDraft(
        track_id="backend-py",
        headline="Backend Engineer",
        summary=[
            TailoredTextClaim(
                evidence_id="EVIDENCE:SUM-02",
                text="Electronics enthusiast designing embedded boards.",
            )
        ],
        experience=[
            TailoredExperienceItem(
                evidence_id="EVIDENCE:EXP-02",
                organization="Circuit Workshop",
                role="PCB Technician",
                start_date="2020-01",
                end_date="2021-12",
                location="Montevideo",
                highlights=[],
            )
        ],
        projects=[
            TailoredProjectItem(
                evidence_id="EVIDENCE:PROJ-02",
                name="Solar MPPT Board",
                summary="Custom DC-DC power controller.",
                url="https://github.com/example/solar-mppt",
                highlights=[],
            )
        ],
        education=[
            TailoredEducationItem(
                evidence_id="EVIDENCE:EDU-02",
                institution="Tech Institute",
                degree="Diploma",
                area="Industrial Electronics",
                start_date="2016-03",
                end_date="2017-12",
            )
        ],
        skills=[
            TailoredSkillGroup(
                evidence_id="EVIDENCE:SKILL-02",
                category="Electronics",
                items=["KiCad"],
            )
        ],
        certifications=[
            TailoredCertificationItem(
                evidence_id="EVIDENCE:CERT-02",
                name="IPC Soldering Certified",
                issuer="IPC",
                date="2021-04",
                url="https://certs.example.test/ipc",
            )
        ],
        languages=[
            TailoredLanguageItem(
                evidence_id="EVIDENCE:LANG-02",
                language="German",
                proficiency="Basic",
            )
        ],
    )

    report = validate_tailored_cv(draft, facts, track)
    assert report.passed is False
    excluded_violations = [v for v in report.violations if v.code == "EXCLUDED_EVIDENCE"]
    assert {v.field_path for v in excluded_violations} == {
        "summary[0]",
        "experience[0]",
        "projects[0]",
        "education[0]",
        "skills[0]",
        "certifications[0]",
        "languages[0]",
    }
    for violation in excluded_violations:
        assert "exclu" in violation.message.lower()


def test_rendercv_hydrates_blank_cert_and_project_urls_in_es_and_en(tmp_path: Path) -> None:
    facts = _rich_master_facts()
    track = TrackProfile(
        track_id="backend-py",
        display_name="Backend Python",
        enabled=True,
        cv_settings=CvSettings(theme="engineeringresumes", locale="es", evidence_tags=["tech"]),
    )
    # Simulate LLM dropping cert.url and proj.url (blank strings)
    draft = TailoredCvDraft(
        track_id="backend-py",
        headline="Backend Engineer",
        summary=[
            TailoredTextClaim(
                evidence_id="EVIDENCE:SUM-01",
                text="Backend engineer building reliable Python APIs.",
            )
        ],
        projects=[
            TailoredProjectItem(
                evidence_id="EVIDENCE:PROJ-01",
                name="JobHunter Engine",
                summary="Self-hosted job search pipeline with FastAPI.",
                url="",
                highlights=[],
            )
        ],
        certifications=[
            TailoredCertificationItem(
                evidence_id="EVIDENCE:CERT-01",
                name="AWS Cloud Practitioner",
                issuer="Amazon Web Services",
                date="2024-05",
                url="",
            )
        ],
    )

    # Direct YAML dict builder hydration in ES and EN
    yaml_es = build_rendercv_yaml_dict(
        draft,
        track,
        target_language="es",
        master_facts=facts,
    )
    assert (
        yaml_es["cv"]["sections"]["Proyectos"][0]["name"]
        == "[JobHunter Engine](https://github.com/example/jobhunter)"
    )
    assert (
        "[AWS Cloud Practitioner](https://certs.example.test/aws-cp)"
        in yaml_es["cv"]["sections"]["Certificaciones"][0]["bullet"]
    )

    yaml_en = build_rendercv_yaml_dict(
        draft,
        track,
        target_language="en",
        master_facts=facts,
    )
    assert (
        yaml_en["cv"]["sections"]["projects"][0]["name"]
        == "[JobHunter Engine](https://github.com/example/jobhunter)"
    )
    assert (
        "[AWS Cloud Practitioner](https://certs.example.test/aws-cp)"
        in yaml_en["cv"]["sections"]["certifications"][0]["bullet"]
    )

    # End-to-end render_validated_cv_pdf hydrates both ES and EN audit YAMLs & compiles PDFs
    pii = PiiSettings(_env_file=None, candidate_full_name="Ada Example")
    for lang, proj_key, cert_key in (
        ("es", "Proyectos", "Certificaciones"),
        ("en", "projects", "certifications"),
    ):
        pdf_out = tmp_path / f"cv_{lang}.pdf"
        audit_out = tmp_path / f"cv_{lang}_audit.yaml"
        artifact = render_validated_cv_pdf(
            draft,
            master_facts=facts,
            track=track,
            output_pdf_path=pdf_out,
            pii=pii,
            target_language=lang,
            allow_translation=(lang == "en"),
            yaml_audit_path=audit_out,
        )
        assert artifact.pdf_path.is_file()
        audit_loaded = yaml.safe_load(audit_out.read_text(encoding="utf-8"))
        assert (
            audit_loaded["cv"]["sections"][proj_key][0]["name"]
            == "[JobHunter Engine](https://github.com/example/jobhunter)"
        )
        assert (
            "[AWS Cloud Practitioner](https://certs.example.test/aws-cp)"
            in audit_loaded["cv"]["sections"][cert_key][0]["bullet"]
        )


def test_yaml_retrocompatibility_and_put_scoring_persists_color_and_excluded_ids(
    tmp_path: Path,
) -> None:
    # Legacy YAML without color or excluded_evidence_ids validates cleanly
    legacy_raw = {
        "schema_version": 1,
        "track_id": "legacy-track",
        "display_name": "Legacy Track",
        "enabled": True,
        "cv_settings": {
            "locale": "es",
            "theme": "engineeringresumes",
            "max_pages": 1,
            "evidence_tags": ["tech"],
        },
    }
    parsed = TrackProfile.model_validate(legacy_raw)
    assert parsed.color is None
    assert parsed.cv_settings.excluded_evidence_ids == []

    env, client = _setup_multiuser_env(tmp_path)

    # Initial GET returns defaults
    get_before = client.get("/api/users/alice/tracks/backend-py/scoring")
    assert get_before.status_code == 200
    assert get_before.json()["color"] is None
    assert get_before.json()["cv_settings"]["excluded_evidence_ids"] == []

    # PUT saves color and deduplicates excluded_evidence_ids
    put_payload = {
        "color": "emerald",
        "search_queries": ["python"],
        "target_roles": ["Backend Engineer"],
        "required_keywords": [],
        "preferred_keywords": [],
        "dealbreakers": [],
        "locations": [],
        "cv_settings": {
            "locale": "es",
            "theme": "engineeringresumes",
            "max_pages": 1,
            "default_language": "es",
            "underline_links": True,
            "evidence_tags": [],
            "excluded_evidence_ids": [
                "EVIDENCE:PROJ-02",
                "EVIDENCE:CERT-02",
                "EVIDENCE:PROJ-02",
            ],
        },
        "lexical_scoring": {},
    }
    put_res = client.put("/api/users/alice/tracks/backend-py/scoring", json=put_payload)
    assert put_res.status_code == 200
    put_cfg = put_res.json()["config"]
    assert put_cfg["color"] == "emerald"
    assert put_cfg["cv_settings"]["excluded_evidence_ids"] == [
        "EVIDENCE:PROJ-02",
        "EVIDENCE:CERT-02",
    ]

    # Survives subsequent GET /scoring and GET /tracks
    get_after = client.get("/api/users/alice/tracks/backend-py/scoring")
    assert get_after.status_code == 200
    assert get_after.json()["color"] == "emerald"
    assert get_after.json()["cv_settings"]["excluded_evidence_ids"] == [
        "EVIDENCE:PROJ-02",
        "EVIDENCE:CERT-02",
    ]

    tracks_res = client.get("/api/users/alice/tracks")
    assert tracks_res.status_code == 200
    track_summary = tracks_res.json()["tracks"][0]
    assert track_summary["color"] == "emerald"
    assert track_summary["cv_settings"]["excluded_evidence_ids"] == [
        "EVIDENCE:PROJ-02",
        "EVIDENCE:CERT-02",
    ]

    # Invalid color value rejected with 422
    bad_color = client.put(
        "/api/users/alice/tracks/backend-py/scoring",
        json={**put_payload, "color": "neon-magenta"},
    )
    assert bad_color.status_code == 422
