"""Unit tests for Fase 8.1: smart qa_cv_gate, non-blocking warnings, and ATS skill rules."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.backend.api.main import create_app
from app.backend.cv_engine.qa_cv_gate import (
    CvHallucinationError,
    validate_tailored_cv,
)
from app.backend.cv_engine.rendercv_runner import (
    _GENTLE_COMPACT_PRESET,
    build_rendercv_yaml_dict,
    prepare_tailored_cv_for_job,
    render_validated_cv_pdf,
)
from app.backend.ingestors.base import compute_dedup_hash
from app.backend.llm.hermes_client import HermesClient
from app.backend.pipeline import recalculate_lexical_scores, run_ingestion_pipeline
from app.hermes.profiles import (
    save_app_config_yaml,
    save_master_facts_yaml,
    save_track_profile_yaml,
    save_user_profile_yaml,
)
from app.shared.config import EnvSettings, PiiSettings, RuntimeBundle, load_user_bundle
from app.shared.contracts import (
    AppYamlConfig,
    CvSettings,
    ExperienceEntry,
    ExperienceHighlight,
    FormAnswers,
    HermesConfig,
    JobOffer,
    LexicalScoringConfig,
    MasterFacts,
    ProjectEntry,
    SkillGroup,
    SummaryFact,
    TailoredCvDraft,
    TailoredExperienceItem,
    TailoredProjectItem,
    TailoredSkillGroup,
    TailoredTextClaim,
    TrackProfile,
    UserProfile,
)
from app.shared.db import init_db, write_transaction
from app.tests.conftest import StaticTestIngestor

SKILL_MD_PATH = Path(__file__).resolve().parents[2] / "skills" / "cv-tailor-rendercv" / "SKILL.md"


def _make_track() -> TrackProfile:
    return TrackProfile(
        track_id="backend-python",
        display_name="Backend Python",
        purpose="Backend Python / APIs con foco en calidad y observabilidad.",
        enabled=True,
        target_roles=["Backend Engineer"],
        required_keywords=["python"],
        preferred_keywords=["fastapi", "postgresql"],
        locations=["Remote"],
        cv_settings=CvSettings(
            locale="es",
            theme="engineeringresumes",
            max_pages=1,
            default_language="es",
            evidence_tags=["tech"],
        ),
        ingestors=["public-json-api"],
        form_answers=FormAnswers(
            introduction="Desarrollador backend Python.",
            salary_note="A convenir.",
            availability_note="Inmediata.",
        ),
    )


def _make_facts(
    *,
    skill_items: list[str] | None = None,
    project_highlight_text: str = "Integró cuatro módulos de reportería en tiempo real.",
    project_highlight_metrics: list[str] | None = None,
) -> MasterFacts:
    return MasterFacts(
        summary_facts=[
            SummaryFact(
                evidence_id="EVIDENCE:SUM-01",
                statement="Desarrollador backend enfocado en Python y APIs confiables.",
                tags=["tech"],
            )
        ],
        experience=[
            ExperienceEntry(
                evidence_id="EVIDENCE:EXP-01",
                organization="Acme Cloud S.A.",
                role="Desarrollador Backend",
                start_date="2024-01",
                end_date="2025-06",
                location="Remoto",
                tags=["tech"],
                highlights=[
                    ExperienceHighlight(
                        evidence_id="EVIDENCE:EXP-01-H1",
                        text="Optimizó consultas reduciendo tiempos de respuesta en 30%.",
                        metrics=["30%"],
                    )
                ],
            )
        ],
        projects=[
            ProjectEntry(
                evidence_id="EVIDENCE:PROJ-01",
                name="ReportHub",
                summary="Plataforma web modular para generación de reportes automatizados.",
                url="https://github.com/example/reporthub",
                tags=["tech"],
                highlights=[
                    ExperienceHighlight(
                        evidence_id="EVIDENCE:PROJ-01-H1",
                        text=project_highlight_text,
                        metrics=project_highlight_metrics or [],
                    )
                ],
            )
        ],
        skills=[
            SkillGroup(
                evidence_id="EVIDENCE:SKILL-01",
                category="Backend y Web",
                items=skill_items
                if skill_items is not None
                else [
                    "Jinja",
                    "Python",
                    "PostgreSQL",
                    "Node.js",
                    "HTML",
                    "CSS",
                    "OAuth",
                    "AWS S3",
                    "EC2",
                ],
                tags=["tech"],
            )
        ],
    )


def _make_base_draft(track: TrackProfile) -> TailoredCvDraft:
    return TailoredCvDraft(
        track_id=track.track_id,
        headline="Desarrollador Backend Python",
        summary=[
            TailoredTextClaim(
                evidence_id="EVIDENCE:SUM-01",
                text="Desarrollador backend enfocado en Python y APIs confiables.",
            )
        ],
        experience=[
            TailoredExperienceItem(
                evidence_id="EVIDENCE:EXP-01",
                organization="Acme Cloud S.A.",
                role="Desarrollador Backend",
                start_date="2024-01",
                end_date="2025-06",
                location="Remoto",
                highlights=[
                    TailoredTextClaim(
                        evidence_id="EVIDENCE:EXP-01-H1",
                        text="Optimizó consultas reduciendo tiempos de respuesta en 30%.",
                    )
                ],
            )
        ],
        projects=[
            TailoredProjectItem(
                evidence_id="EVIDENCE:PROJ-01",
                name="ReportHub",
                summary="Plataforma web modular para generación de reportes automatizados.",
                url="https://github.com/example/reporthub",
                highlights=[
                    TailoredTextClaim(
                        evidence_id="EVIDENCE:PROJ-01-H1",
                        text="Integró cuatro módulos de reportería en tiempo real.",
                    )
                ],
            )
        ],
        skills=[
            TailoredSkillGroup(
                evidence_id="EVIDENCE:SKILL-01",
                category="Backend y Web",
                items=["Python", "PostgreSQL"],
            )
        ],
    )


@pytest.mark.parametrize(
    ("source_skill", "draft_skill"),
    [
        ("Jinja", "Jinja2"),
        ("Jinja", "jinja2"),
        ("Python", "Python 3"),
        ("Python", "python3"),
        ("PostgreSQL", "Postgres"),
        ("Postgres", "PostgreSQL"),
        ("Node.js", "NodeJS"),
        ("Node.js", "Node"),
        ("HTML", "HTML5"),
        ("CSS", "CSS3"),
        ("OAuth", "OAuth2"),
        ("JavaScript", "JS"),
        ("TypeScript", "TS"),
        ("Kubernetes", "K8s"),
    ],
)
def test_qa_gate_approves_normalized_skill_versions_and_aliases(
    source_skill: str,
    draft_skill: str,
) -> None:
    track = _make_track()
    facts = _make_facts(skill_items=[source_skill])
    draft = _make_base_draft(track)
    draft.skills[0].items = [draft_skill]

    report = validate_tailored_cv(draft, facts, track)
    assert report.passed is True, report.violations


def test_qa_gate_approves_parenthetical_skill_annotations_and_rejects_unknown_tech() -> None:
    track = _make_track()
    facts = _make_facts(skill_items=["PostgreSQL", "Kubernetes"])
    draft = _make_base_draft(track)
    draft.skills[0].items = ["PostgreSQL (SQL)", "Kubernetes (K8s)"]

    report = validate_tailored_cv(draft, facts, track)
    assert report.passed is True, report.violations

    # Without Kubernetes in master_facts, adding it must still raise UNAUTHORIZED_SKILL
    facts_without_k8s = _make_facts(skill_items=["PostgreSQL", "Python"])
    bad_draft = _make_base_draft(track)
    bad_draft.skills[0].items = ["PostgreSQL (SQL)", "Kubernetes"]

    bad_report = validate_tailored_cv(bad_draft, facts_without_k8s, track)
    assert bad_report.passed is False
    assert any(v.code == "UNAUTHORIZED_SKILL" for v in bad_report.violations)


@pytest.mark.parametrize(
    ("highlight_text", "highlight_metrics", "summary_text"),
    [
        (
            "Integró cuatro módulos de reportería en tiempo real.",
            [],
            "Plataforma web con 4 módulos de reportería automatizada.",
        ),
        (
            "Built four automated ETL connectors for finance.",
            [],
            "Modular web platform coordinating 4 automated connectors.",
        ),
        (
            "Coordinó pipelines diarios.",
            ["4"],
            "Plataforma modular con 4 pipelines automatizados.",
        ),
    ],
)
def test_qa_gate_approves_project_summary_number_grounded_in_project_highlights_or_words(
    highlight_text: str,
    highlight_metrics: list[str],
    summary_text: str,
) -> None:
    track = _make_track()
    facts = _make_facts(
        project_highlight_text=highlight_text,
        project_highlight_metrics=highlight_metrics,
    )
    draft = _make_base_draft(track)
    draft.projects[0].summary = summary_text
    draft.projects[0].highlights[0].text = highlight_text

    report = validate_tailored_cv(draft, facts, track)
    assert report.passed is True, report.violations


def test_qa_gate_allows_known_tech_alphanumeric_tokens_but_flags_invented_metrics() -> None:
    track = _make_track()
    facts = _make_facts()
    draft = _make_base_draft(track)
    draft.summary[
        0
    ].text = "Desarrollador backend con Python3, Jinja2, HTML5, CSS3, OAuth2, S3 y EC2."
    draft.projects[0].summary = "Motor de plantillas en Jinja2 y Python3 desplegado en EC2 y S3."

    ok_report = validate_tailored_cv(draft, facts, track)
    assert ok_report.passed is True, ok_report.violations

    # Invented metrics and years must still trigger HALLUCINATED_METRIC
    for bad_text in (
        "Redujo costos en 99% usando Python3.",
        "Mejoró throughput en 75% sobre EC2.",
        "Ingeniero con 10+ años en Python3.",
        "Diseñado desde 2019 en Jinja2.",
    ):
        bad_draft = _make_base_draft(track)
        bad_draft.summary[0].text = bad_text
        bad_report = validate_tailored_cv(bad_draft, facts, track)
        assert bad_report.passed is False, f"Expected failure for: {bad_text}"
        assert any(v.code == "HALLUCINATED_METRIC" for v in bad_report.violations)


def test_render_validated_cv_pdf_non_strict_compiles_with_spanish_warnings_and_strict_blocks(
    tmp_path: Path,
) -> None:
    track = _make_track()
    facts = _make_facts()
    draft = _make_base_draft(track)
    draft.experience[0].highlights[0].text = "Optimizó consultas reduciendo tiempos en 99%."
    draft.experience[0].start_date = "2020-01"
    pii = PiiSettings(_env_file=None, CANDIDATE_FULL_NAME="Alex Candidate")

    # strict_qa=False compiles PDF and returns Spanish warnings
    soft_pdf = tmp_path / "soft_warnings.pdf"
    artifact = render_validated_cv_pdf(
        draft,
        master_facts=facts,
        track=track,
        output_pdf_path=soft_pdf,
        pii=pii,
        strict_qa=False,
    )
    assert soft_pdf.is_file()
    assert soft_pdf.read_bytes()[:5] == b"%PDF-"
    assert len(artifact.qa_warnings) >= 2
    codes = {w.code for w in artifact.qa_warnings}
    assert "HALLUCINATED_METRIC" in codes
    assert "IMMUTABLE_FIELD_MUTATED" in codes
    # Clear Spanish wording
    assert all(w.message.strip() for w in artifact.qa_warnings)
    assert any(
        "revisá" in w.message.lower() or "esperaba" in w.message.lower()
        for w in artifact.qa_warnings
    )

    # strict_qa=True keeps fail-closed behavior and writes no PDF
    strict_pdf = tmp_path / "strict_blocked.pdf"
    with pytest.raises(CvHallucinationError):
        render_validated_cv_pdf(
            draft,
            master_facts=facts,
            track=track,
            output_pdf_path=strict_pdf,
            pii=pii,
            strict_qa=True,
        )
    assert not strict_pdf.exists()


def test_render_validated_cv_pdf_non_strict_still_blocks_pii_leak_and_empty_sections(
    tmp_path: Path,
) -> None:
    track = _make_track()
    facts = _make_facts()
    pii = PiiSettings(_env_file=None, CANDIDATE_FULL_NAME="Alex Candidate")

    # 1. PII leak in text must still raise CvHallucinationError even with strict_qa=False
    pii_draft = _make_base_draft(track)
    pii_draft.summary[0].text = "Contacto directo: leak@example.org o +54 9 11 5555-8888."
    pii_pdf = tmp_path / "pii_blocked.pdf"
    with pytest.raises(CvHallucinationError) as pii_exc:
        render_validated_cv_pdf(
            pii_draft,
            master_facts=facts,
            track=track,
            output_pdf_path=pii_pdf,
            pii=pii,
            strict_qa=False,
        )
    assert any(v.code == "PII_LEAK_DETECTED" for v in pii_exc.value.violations)
    assert not pii_pdf.exists()

    # 2. Empty CV sections must still raise CvHallucinationError even with strict_qa=False
    empty_draft = TailoredCvDraft(track_id=track.track_id, headline="Backend")
    empty_pdf = tmp_path / "empty_blocked.pdf"
    with pytest.raises(CvHallucinationError) as empty_exc:
        render_validated_cv_pdf(
            empty_draft,
            master_facts=facts,
            track=track,
            output_pdf_path=empty_pdf,
            pii=pii,
            strict_qa=False,
        )
    assert any(v.code == "EMPTY_CV_SECTIONS" for v in empty_exc.value.violations)
    assert not empty_pdf.exists()


def test_prepare_tailored_cv_for_job_defaults_non_strict_and_deduplicates_variant_warnings(
    tmp_path: Path,
) -> None:
    track = _make_track()
    facts = _make_facts()
    db_path = tmp_path / "jobs.sqlite"
    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=tmp_path,
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="hermes",
    )
    user = UserProfile(user_id="dev", display_name="Dev")
    bundle = RuntimeBundle(
        env=env,
        config=AppYamlConfig(hermes=HermesConfig(provider="hermes", model_provider="opencode-go")),
        master_facts=facts,
        tracks={track.track_id: track},
        user=user,
        user_dir=tmp_path / "users" / user.user_id,
    )
    offer = JobOffer(
        source_id="public-json-api",
        external_id="offer-f81-1",
        dedup_hash=compute_dedup_hash(
            "public-json-api",
            "Backend Engineer",
            "Cloud Corp",
            "https://example.org/offer-f81-1",
        ),
        title="Backend Engineer",
        company="Cloud Corp",
        url="https://example.org/offer-f81-1",
        work_mode="remote",
        description_raw="Python and PostgreSQL backend.",
    )
    run_ingestion_pipeline(
        bundle,
        dry_run=False,
        ingestors=[StaticTestIngestor("public-json-api", [offer])],
    )

    draft_with_warning = _make_base_draft(track)
    draft_with_warning.experience[0].highlights[0].text = "Redujo latencia en 99%."

    def fake_hermes_runner(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=draft_with_warning.model_dump_json(),
            stderr="",
        )

    client = HermesClient.from_bundle(bundle, runner=fake_hermes_runner)
    prepared = prepare_tailored_cv_for_job(
        bundle,
        job_id=1,
        track_id=track.track_id,
        language="both",
        pii=PiiSettings(_env_file=None, CANDIDATE_FULL_NAME="Alex Candidate"),
        client=client,
    )

    assert set(prepared.variants.keys()) == {"es", "en"}
    assert prepared.variants["es"].pdf_path.is_file()
    assert prepared.variants["en"].pdf_path.is_file()
    # Both variants triggered the same HALLUCINATED_METRIC warning; bundle must deduplicate it
    metric_warnings = [w for w in prepared.qa_warnings if w.code == "HALLUCINATED_METRIC"]
    assert len(metric_warnings) == 1
    assert prepared.qa_warnings == sorted(
        prepared.qa_warnings, key=lambda w: (w.code, w.field_path, w.message)
    )


def test_cv_tailor_skill_md_contains_ats_p1_p2_p3_projects_honesty_and_trim_order() -> None:
    content = SKILL_MD_PATH.read_text(encoding="utf-8")
    lower = content.lower()
    assert "P1" in content
    assert "P2" in content
    assert "P3" in content
    assert "Rewording is fine; strengthening is not" in content
    assert "2–3" in content or "2-3" in content
    assert "PostgreSQL (SQL)" in content or "Kubernetes (K8s)" in content
    # Explicit page trimming order (old role bullets -> skill rows -> unrelated certs -> summary)
    assert "recorte" in lower
    assert "certificaciones" in lower
    assert "summary" in lower


def _build_f81_api_workspace(tmp_path: Path) -> tuple[EnvSettings, str, TrackProfile]:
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

    user = UserProfile(user_id="dev", display_name="Dev", cv_enabled=True)
    save_user_profile_yaml(user.model_dump(mode="json"), users_dir, db_path=db_path)

    facts = _make_facts()
    save_master_facts_yaml(
        facts.model_dump(mode="json"),
        users_dir / user.user_id / "master_facts.yaml",
    )

    track = _make_track().model_copy(
        update={
            "required_keywords": ["python", "fastapi"],
            "lexical_scoring": LexicalScoringConfig(min_score=60.0),
        }
    )
    save_track_profile_yaml(
        track.model_dump(mode="json"),
        users_dir / user.user_id / "tracks",
        db_path=db_path,
        user_id=user.user_id,
    )

    env = EnvSettings(
        _env_file=None,
        jobhunter_data_dir=data_dir,
        jobhunter_config_path=config_path,
        jobhunter_db_path=db_path,
        llm_provider="mock",
    )
    return env, user.user_id, track


def test_manual_offer_forces_prefilter_pass_and_survives_lexical_recalculation(
    tmp_path: Path,
) -> None:
    env, user_id, track = _build_f81_api_workspace(tmp_path)
    client = TestClient(create_app(env))

    # Short description that misses required_keywords ("python", "fastapi") and min_score (60)
    create_res = client.post(
        f"/api/users/{user_id}/jobs/manual",
        json={
            "title": "Coordinador Operativo",
            "company": "Empresa Local",
            "url": "https://example.org/jobs/manual-short-1",
            "description": "Rol generalista con atención a clientes.",
            "track_id": track.track_id,
        },
    )
    assert create_res.status_code == 201, create_res.text
    detail = create_res.json()
    job_id = detail["job"]["id"]
    assert len(detail["matches"]) == 1
    match = detail["matches"][0]
    assert match["prefilter_passed"] is True
    assert match["lexical_score"] is not None
    assert match["lexical_score"] < 60.0
    assert match["lexical_breakdown"] is not None

    # Immediately visible in GET /jobs?prefilter_only=true
    list_res = client.get(
        f"/api/users/{user_id}/jobs",
        params={"track_id": track.track_id, "prefilter_only": "true"},
    )
    assert list_res.status_code == 200
    listed_ids = [item["job"]["id"] for item in list_res.json()["items"]]
    assert job_id in listed_ids

    # Simulate an existing AI evaluation on the manual offer, then run recalculate_lexical_scores
    scored_at = "2026-12-30T15:00:00Z"
    conn = init_db(env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                """
                UPDATE job_matches
                SET score_grade = 'B',
                    score_numeric = 78.0,
                    rationale = 'Buen encaje estratégico manual.',
                    scored_at = ?
                WHERE user_id = ? AND job_id = ? AND track_id = ?;
                """,
                (scored_at, user_id, job_id, track.track_id),
            )
    finally:
        conn.close()

    bundle = load_user_bundle(env, user_id=user_id)
    recalculated = recalculate_lexical_scores(bundle, track_id=track.track_id)
    assert recalculated >= 1

    # Manual offer must still have prefilter_passed=True and untouched AI columns
    after_res = client.get(
        f"/api/users/{user_id}/jobs/{job_id}",
        params={"track_id": track.track_id},
    )
    assert after_res.status_code == 200
    after_match = after_res.json()["matches"][0]
    assert after_match["prefilter_passed"] is True
    assert after_match["score_grade"] == "B"
    assert after_match["score_numeric"] == 78.0
    assert after_match["rationale"] == "Buen encaje estratégico manual."
    assert after_match["scored_at"] is not None


def test_api_prepare_cv_returns_200_with_pdf_and_spanish_qa_warnings_on_soft_violations(
    tmp_path: Path,
) -> None:
    env, user_id, track = _build_f81_api_workspace(tmp_path)
    draft_with_soft_issues = _make_base_draft(track)
    draft_with_soft_issues.experience[0].highlights[0].text = "Optimizó consultas en 99%."
    draft_with_soft_issues.skills[0].items = ["Python", "Kubernetes"]

    class SoftWarningHermesClient(HermesClient):
        def tailor_cv(
            self,
            offer: JobOffer,
            track_arg: TrackProfile,
            master_facts: MasterFacts,
            **kwargs: object,
        ) -> TailoredCvDraft:
            _ = (offer, track_arg, master_facts, kwargs)
            return draft_with_soft_issues

    pii = PiiSettings(_env_file=None, CANDIDATE_FULL_NAME="Alex Candidate")
    client = TestClient(
        create_app(
            env,
            pii=pii,
            client_factory=lambda b: SoftWarningHermesClient(config=b.config.hermes),
        )
    )

    create_res = client.post(
        f"/api/users/{user_id}/jobs/manual",
        json={
            "title": "Backend Python",
            "company": "Acme Cloud",
            "url": "https://example.org/jobs/prepare-soft-1",
            "description": "Python FastAPI backend.",
            "track_id": track.track_id,
        },
    )
    assert create_res.status_code == 201
    job_id = create_res.json()["job"]["id"]

    prep_res = client.post(
        f"/api/users/{user_id}/jobs/{job_id}/prepare-cv",
        json={"track_id": track.track_id, "language": "es"},
    )
    assert prep_res.status_code == 200, prep_res.text
    body = prep_res.json()
    warnings = body["qa_warnings"]
    assert len(warnings) >= 2
    codes = {w["code"] for w in warnings}
    assert "HALLUCINATED_METRIC" in codes
    assert "UNAUTHORIZED_SKILL" in codes
    assert all(w["field_path"] and w["message"] for w in warnings)
    assert any(
        "revisá" in w["message"].lower() or "no figura" in w["message"].lower() for w in warnings
    )

    pdf_res = client.get(body["cv_download_url"])
    assert pdf_res.status_code == 200
    assert pdf_res.content[:5] == b"%PDF-"


@pytest.mark.parametrize("failure_mode", ["pii", "empty"])
def test_api_prepare_cv_returns_422_and_writes_no_pdf_on_hard_blocks(
    tmp_path: Path,
    failure_mode: str,
) -> None:
    env, user_id, track = _build_f81_api_workspace(tmp_path)

    if failure_mode == "pii":
        bad_draft = _make_base_draft(track)
        bad_draft.summary[0].text = "Contacto directo: leak@example.org."
        expected_code = "PII_LEAK_DETECTED"
    else:
        bad_draft = TailoredCvDraft(track_id=track.track_id, headline="Backend")
        expected_code = "EMPTY_CV_SECTIONS"

    class HardBlockHermesClient(HermesClient):
        def tailor_cv(
            self,
            offer: JobOffer,
            track_arg: TrackProfile,
            master_facts: MasterFacts,
            **kwargs: object,
        ) -> TailoredCvDraft:
            _ = (offer, track_arg, master_facts, kwargs)
            return bad_draft

    pii = PiiSettings(_env_file=None, CANDIDATE_FULL_NAME="Alex Candidate")
    client = TestClient(
        create_app(
            env,
            pii=pii,
            client_factory=lambda b: HardBlockHermesClient(config=b.config.hermes),
        )
    )

    create_res = client.post(
        f"/api/users/{user_id}/jobs/manual",
        json={
            "title": "Backend Python",
            "company": "Acme Cloud",
            "url": f"https://example.org/jobs/prepare-hard-{failure_mode}",
            "description": "Python FastAPI backend.",
            "track_id": track.track_id,
        },
    )
    assert create_res.status_code == 201
    job_id = create_res.json()["job"]["id"]

    prep_res = client.post(
        f"/api/users/{user_id}/jobs/{job_id}/prepare-cv",
        json={"track_id": track.track_id, "language": "es"},
    )
    assert prep_res.status_code == 422, prep_res.text
    codes = {v["code"] for v in prep_res.json()["violations"]}
    assert expected_code in codes

    cvs_dir = env.jobhunter_data_dir / "cvs"
    generated_pdfs = list(cvs_dir.rglob("*.pdf")) if cvs_dir.exists() else []
    assert generated_pdfs == []


def test_build_rendercv_yaml_dict_sets_international_phone_format_across_compact_levels() -> None:
    track = _make_track()
    draft = _make_base_draft(track)

    yaml_c0 = build_rendercv_yaml_dict(draft, track, compact_level=0)
    assert yaml_c0["design"]["header"]["connections"]["phone_number_format"] == "international"

    yaml_c1 = build_rendercv_yaml_dict(draft, track, compact_level=1)
    assert yaml_c1["design"]["header"]["connections"]["phone_number_format"] == "international"
    for preset_key, preset_val in _GENTLE_COMPACT_PRESET["header"].items():
        assert yaml_c1["design"]["header"][preset_key] == preset_val


def test_render_validated_cv_pdf_compiles_with_international_phone_number(
    tmp_path: Path,
) -> None:
    from rendercv.schema.models.design.built_in_design import available_themes
    from rendercv.schema.models.rendercv_model import RenderCVModel

    track = _make_track()
    facts = _make_facts()
    draft = _make_base_draft(track)
    pii = PiiSettings(
        _env_file=None,
        candidate_full_name="Alex Candidate",
        candidate_phone="+54 9 11 1234-5678",
    )

    # Every built-in theme must accept phone_number_format: "international"
    for theme_name in available_themes:
        themed_track = track.model_copy(
            update={"cv_settings": track.cv_settings.model_copy(update={"theme": theme_name})}
        )
        yaml_dict = build_rendercv_yaml_dict(draft, themed_track, compact_level=1)
        assert (
            yaml_dict["design"]["header"]["connections"]["phone_number_format"] == "international"
        )
        yaml_dict["cv"]["phone"] = "+54 9 11 1234-5678"
        validated = RenderCVModel.model_validate(yaml_dict)
        assert validated.design.header.connections.phone_number_format == "international"

    pdf_path = tmp_path / "intl_phone.pdf"
    audit_path = tmp_path / "intl_phone_audit.yaml"
    artifact = render_validated_cv_pdf(
        draft,
        master_facts=facts,
        track=track,
        output_pdf_path=pdf_path,
        pii=pii,
        yaml_audit_path=audit_path,
    )
    assert artifact.pdf_path == pdf_path
    assert pdf_path.is_file()
    assert pdf_path.read_bytes()[:5] == b"%PDF-"
    audit_loaded = yaml.safe_load(audit_path.read_text(encoding="utf-8"))
    assert audit_loaded["design"]["header"]["connections"]["phone_number_format"] == "international"


def test_api_persists_per_variant_qa_warnings_across_prepare_get_and_clean_regeneration(
    tmp_path: Path,
) -> None:
    env, user_id, track = _build_f81_api_workspace(tmp_path)

    draft_es_warn = _make_base_draft(track)
    draft_es_warn.experience[0].highlights[0].text = "Optimizó consultas en 99%."
    draft_clean = _make_base_draft(track)

    current_draft: dict[str, TailoredCvDraft] = {"es": draft_es_warn, "en": draft_clean}

    class VariantDraftHermesClient(HermesClient):
        def tailor_cv(
            self,
            offer: JobOffer,
            track_arg: TrackProfile,
            master_facts: MasterFacts,
            **kwargs: object,
        ) -> TailoredCvDraft:
            _ = (offer, track_arg, master_facts)
            lang = str(kwargs.get("target_language") or "es")
            return current_draft[lang]

    pii = PiiSettings(_env_file=None, CANDIDATE_FULL_NAME="Alex Candidate")
    client = TestClient(
        create_app(
            env,
            pii=pii,
            client_factory=lambda b: VariantDraftHermesClient(config=b.config.hermes),
        )
    )

    create_res = client.post(
        f"/api/users/{user_id}/jobs/manual",
        json={
            "title": "Backend Python",
            "company": "Acme Cloud",
            "url": "https://example.org/jobs/persist-qa-warnings-1",
            "description": "Python FastAPI backend.",
            "track_id": track.track_id,
        },
    )
    assert create_res.status_code == 201
    job_id = create_res.json()["job"]["id"]

    # 1. Prepare ES with fabricated 99% metric -> persisted under cv_qa_warnings["es"]
    prep_es = client.post(
        f"/api/users/{user_id}/jobs/{job_id}/prepare-cv",
        json={"track_id": track.track_id, "language": "es"},
    )
    assert prep_es.status_code == 200, prep_es.text
    prep_es_body = prep_es.json()
    assert "es" in prep_es_body["application"]["cv_qa_warnings"]
    assert any(
        w["code"] == "HALLUCINATED_METRIC"
        for w in prep_es_body["application"]["cv_qa_warnings"]["es"]
    )

    # Verify persistence on GET detail and GET list
    detail_res = client.get(
        f"/api/users/{user_id}/jobs/{job_id}",
        params={"track_id": track.track_id},
    )
    assert detail_res.status_code == 200
    detail_app = detail_res.json()["applications"][0]
    assert "es" in detail_app["cv_qa_warnings"]
    assert any(w["code"] == "HALLUCINATED_METRIC" for w in detail_app["cv_qa_warnings"]["es"])

    list_res = client.get(
        f"/api/users/{user_id}/jobs",
        params={"track_id": track.track_id},
    )
    assert list_res.status_code == 200
    listed_item = next(item for item in list_res.json()["items"] if item["job"]["id"] == job_id)
    assert "es" in listed_item["application"]["cv_qa_warnings"]
    assert any(
        w["code"] == "HALLUCINATED_METRIC"
        for w in listed_item["application"]["cv_qa_warnings"]["es"]
    )

    # 2. Prepare EN with clean draft -> preserves "es" warning, no "en" key
    prep_en = client.post(
        f"/api/users/{user_id}/jobs/{job_id}/prepare-cv",
        json={"track_id": track.track_id, "language": "en"},
    )
    assert prep_en.status_code == 200, prep_en.text
    en_app = prep_en.json()["application"]
    assert "es" in en_app["cv_qa_warnings"]
    assert "en" not in en_app["cv_qa_warnings"]

    detail_after_en = client.get(
        f"/api/users/{user_id}/jobs/{job_id}",
        params={"track_id": track.track_id},
    )
    assert detail_after_en.status_code == 200
    detail_after_en_app = detail_after_en.json()["applications"][0]
    assert "es" in detail_after_en_app["cv_qa_warnings"]
    assert "en" not in detail_after_en_app["cv_qa_warnings"]

    # 3. Regenerate ES with clean draft -> clears "es" key automatically
    current_draft["es"] = draft_clean
    prep_es_clean = client.post(
        f"/api/users/{user_id}/jobs/{job_id}/prepare-cv",
        json={"track_id": track.track_id, "language": "es"},
    )
    assert prep_es_clean.status_code == 200, prep_es_clean.text
    assert prep_es_clean.json()["application"]["cv_qa_warnings"] == {}

    detail_after_clean = client.get(
        f"/api/users/{user_id}/jobs/{job_id}",
        params={"track_id": track.track_id},
    )
    assert detail_after_clean.status_code == 200
    assert detail_after_clean.json()["applications"][0]["cv_qa_warnings"] == {}
