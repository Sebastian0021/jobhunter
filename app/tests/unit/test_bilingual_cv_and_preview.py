"""Tests for Fase 8 Task 2: bilingual CVs, QA translation gate, and offline preview."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from rendercv.schema.models.rendercv_model import RenderCVModel

from app.backend.cv_engine.qa_cv_gate import (
    CvHallucinationError,
    assert_tailored_cv_valid,
    validate_tailored_cv,
)
from app.backend.cv_engine.rendercv_runner import (
    build_rendercv_yaml_dict,
    count_pdf_pages,
    prepare_tailored_cv_for_job,
    render_template_preview_pdf,
    render_validated_cv_pdf,
)
from app.backend.cv_engine.rendercv_runner import main as rendercv_main
from app.backend.ingestors.base import compute_dedup_hash
from app.backend.llm.hermes_client import HermesClient
from app.backend.pipeline import run_ingestion_pipeline
from app.shared.config import EnvSettings, RuntimeBundle, save_user_contact
from app.shared.contracts import (
    AppYamlConfig,
    CertificationEntry,
    CvSettings,
    EducationEntry,
    ExperienceEntry,
    ExperienceHighlight,
    FormAnswers,
    HermesConfig,
    JobOffer,
    LanguageEntry,
    MasterFacts,
    ProjectEntry,
    SkillGroup,
    SocialNetworkEntry,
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
    UserContactProfile,
    UserProfile,
)
from app.shared.db import connect_db
from app.tests.conftest import StaticTestIngestor


def _make_spanish_track(*, max_pages: int = 1, underline_links: bool = True) -> TrackProfile:
    return TrackProfile(
        track_id="backend-cloud",
        display_name="Backend & Cloud",
        purpose="Posicionarme como desarrollador backend senior en equipos remotos de producto.",
        enabled=True,
        target_roles=["Desarrollador Backend", "Ingeniero de Software"],
        required_keywords=["python", "sql"],
        preferred_keywords=["fastapi", "docker"],
        locations=["Remoto"],
        cv_settings=CvSettings(
            locale="es",
            theme="classic",
            max_pages=max_pages,
            default_language="es",
            underline_links=underline_links,
            evidence_tags=["tech"],
        ),
        ingestors=["public-json-api"],
        form_answers=FormAnswers(
            introduction="Desarrollador backend con foco en APIs escalables.",
            salary_note="A convenir según alcance.",
            availability_note="Disponible en 15 días.",
        ),
    )


def _make_spanish_facts() -> MasterFacts:
    return MasterFacts(
        summary_facts=[
            SummaryFact(
                evidence_id="EVIDENCE:SUM-01",
                statement=(
                    "Desarrollador backend especializado en Python y SQL "
                    "con mejoras de 35% en latencia."
                ),
                tags=["tech"],
            )
        ],
        experience=[
            ExperienceEntry(
                evidence_id="EVIDENCE:EXP-01",
                organization="Norte Cloud S.A.",
                role="Desarrollador Backend",
                start_date="2022-03",
                end_date="2025-01",
                location="Remoto",
                tags=["tech"],
                highlights=[
                    ExperienceHighlight(
                        evidence_id="EVIDENCE:EXP-01-H1",
                        text="Redujo la latencia p95 de APIs en 35% mediante índices SQL.",
                        metrics=["35%", "p95"],
                    )
                ],
            )
        ],
        projects=[
            ProjectEntry(
                evidence_id="EVIDENCE:PROJ-01",
                name="LedgerSync",
                summary="Servicio de conciliación contable para 10k eventos diarios.",
                url="https://github.com/example/ledgersync",
                tags=["tech"],
                highlights=[
                    ExperienceHighlight(
                        evidence_id="EVIDENCE:PROJ-01-H1",
                        text="Automatizó reportes diarios reduciendo errores manuales en 50%.",
                        metrics=["50%"],
                    )
                ],
            )
        ],
        education=[
            EducationEntry(
                evidence_id="EVIDENCE:EDU-01",
                institution="Universidad Nacional de Ingeniería",
                degree="Licenciatura",
                area="Ciencias de la Computación",
                start_date="2017-03",
                end_date="2021-12",
                tags=["tech"],
            )
        ],
        skills=[
            SkillGroup(
                evidence_id="EVIDENCE:SKILL-01",
                category="Lenguajes y Frameworks",
                items=["Python", "FastAPI", "SQL", "Docker"],
                tags=["tech"],
            )
        ],
        certifications=[
            CertificationEntry(
                evidence_id="EVIDENCE:CERT-01",
                name="Arquitecto Cloud Asociado",
                issuer="AWS",
                date="2024-06",
                url="https://aws.amazon.com/verification/cert-123",
                tags=["tech"],
            )
        ],
        languages=[
            LanguageEntry(
                evidence_id="EVIDENCE:LANG-01",
                language="Español",
                proficiency="Nativo",
            ),
            LanguageEntry(
                evidence_id="EVIDENCE:LANG-02",
                language="Inglés",
                proficiency="Avanzado C1",
            ),
        ],
    )


def _make_abundant_facts() -> MasterFacts:
    """Create a dense MasterFacts that overflows 1 page at normal spacing and needs compaction."""
    experiences = [
        ExperienceEntry(
            evidence_id=f"EVIDENCE:EXP-DENSE-{idx:02d}",
            organization=f"Corporación Tecnológica {idx}",
            role=f"Ingeniero Backend Senior {idx}",
            start_date=f"20{17 + idx}-01",
            end_date=f"20{18 + idx}-12",
            location="Remoto",
            tags=["tech"],
            highlights=[
                ExperienceHighlight(
                    evidence_id=f"EVIDENCE:EXP-DENSE-{idx:02d}-H{h}",
                    text=(
                        f"Diseñó y operó microservicios críticos de ingesta y procesamiento "
                        f"asincrónico reduciendo tiempos de respuesta en {15 + h * 5}% sobre "
                        f"bases relacionales de alta concurrencia."
                    ),
                    metrics=[f"{15 + h * 5}%"],
                )
                for h in range(1, 4)
            ],
        )
        for idx in range(1, 5)
    ]
    return MasterFacts(
        summary_facts=[
            SummaryFact(
                evidence_id="EVIDENCE:SUM-DENSE-01",
                statement=(
                    "Ingeniero de software orientado a arquitectura backend resiliente, "
                    "bases de datos SQL y automatización operativa con foco en rendimiento."
                ),
                tags=["tech"],
            )
        ],
        experience=experiences,
        projects=[
            ProjectEntry(
                evidence_id="EVIDENCE:PROJ-DENSE-01",
                name="PipelineMonitor",
                summary="Herramienta de observabilidad liviana para pipelines de datos.",
                url="https://github.com/example/pipelinemonitor",
                tags=["tech"],
                highlights=[
                    ExperienceHighlight(
                        evidence_id="EVIDENCE:PROJ-DENSE-01-H1",
                        text="Disminuyó tiempos de diagnóstico de incidentes en 40%.",
                        metrics=["40%"],
                    )
                ],
            )
        ],
        education=[
            EducationEntry(
                evidence_id="EVIDENCE:EDU-DENSE-01",
                institution="Universidad Nacional de Ingeniería",
                degree="Ingeniería",
                area="Sistemas de Información",
                start_date="2014-03",
                end_date="2019-12",
                tags=["tech"],
            )
        ],
        skills=[
            SkillGroup(
                evidence_id="EVIDENCE:SKILL-DENSE-01",
                category="Backend",
                items=["Python", "FastAPI", "PostgreSQL", "SQLite", "Docker", "Linux"],
                tags=["tech"],
            )
        ],
        certifications=[
            CertificationEntry(
                evidence_id="EVIDENCE:CERT-DENSE-01",
                name="Arquitecto Cloud Asociado",
                issuer="AWS",
                date="2024-06",
                url="https://aws.amazon.com/verification/dense-123",
                tags=["tech"],
            )
        ],
        languages=[
            LanguageEntry(
                evidence_id="EVIDENCE:LANG-DENSE-01",
                language="Español",
                proficiency="Nativo",
            ),
            LanguageEntry(
                evidence_id="EVIDENCE:LANG-DENSE-02",
                language="Inglés",
                proficiency="Profesional B2",
            ),
        ],
    )


def _make_offer() -> JobOffer:
    return JobOffer(
        source_id="public-json-api",
        external_id="offer-f8-1",
        dedup_hash=compute_dedup_hash(
            "public-json-api",
            "Senior Backend Engineer",
            "Horizon Tech",
            "https://example.org/offer-f8-1",
        ),
        title="Senior Backend Engineer",
        company="Horizon Tech",
        url="https://example.org/offer-f8-1",
        work_mode="remote",
        description_raw="Looking for a Python, FastAPI, SQL, and Docker backend engineer.",
    )


def _make_translated_english_draft(track: TrackProfile) -> TailoredCvDraft:
    return TailoredCvDraft(
        track_id=track.track_id,
        headline="Backend Developer",
        summary=[
            TailoredTextClaim(
                evidence_id="EVIDENCE:SUM-01",
                text=(
                    "Backend developer specialized in Python and SQL "
                    "delivering 35% latency improvements."
                ),
            )
        ],
        experience=[
            TailoredExperienceItem(
                evidence_id="EVIDENCE:EXP-01",
                organization="Norte Cloud S.A.",
                role="Backend Developer",
                start_date="2022-03",
                end_date="2025-01",
                location="Remote",
                highlights=[
                    TailoredTextClaim(
                        evidence_id="EVIDENCE:EXP-01-H1",
                        text="Cut API p95 latency by 35% through SQL indexing.",
                    )
                ],
            )
        ],
        projects=[
            TailoredProjectItem(
                evidence_id="EVIDENCE:PROJ-01",
                name="LedgerSync",
                summary="Accounting reconciliation service handling 10k daily events.",
                url="https://github.com/example/ledgersync",
                highlights=[
                    TailoredTextClaim(
                        evidence_id="EVIDENCE:PROJ-01-H1",
                        text="Automated daily reporting reducing manual errors by 50%.",
                    )
                ],
            )
        ],
        education=[
            TailoredEducationItem(
                evidence_id="EVIDENCE:EDU-01",
                institution="Universidad Nacional de Ingeniería",
                degree="Bachelor of Science",
                area="Computer Science",
                start_date="2017-03",
                end_date="2021-12",
            )
        ],
        skills=[
            TailoredSkillGroup(
                evidence_id="EVIDENCE:SKILL-01",
                category="Languages & Frameworks",
                items=["Python", "FastAPI", "SQL"],
            )
        ],
        certifications=[
            TailoredCertificationItem(
                evidence_id="EVIDENCE:CERT-01",
                name="Cloud Architect Associate",
                issuer="AWS",
                date="2024-06",
                url="https://aws.amazon.com/verification/cert-123",
            )
        ],
        languages=[
            TailoredLanguageItem(
                evidence_id="EVIDENCE:LANG-01",
                language="Spanish",
                proficiency="Native",
            ),
            TailoredLanguageItem(
                evidence_id="EVIDENCE:LANG-02",
                language="English",
                proficiency="Advanced C1",
            ),
        ],
        form_answers={
            "introduction": "Backend developer focused on scalable APIs.",
            "availability_note": "Available in 15 days.",
        },
    )


def test_hermes_tailor_prompt_includes_language_pages_purpose_and_excludes_contact_pii(
    tmp_path: Path,
) -> None:
    env = EnvSettings(_env_file=None, JOBHUNTER_DATA_DIR=tmp_path, LLM_PROVIDER="hermes")
    contact = UserContactProfile(
        full_name="Lucía Privada",
        email="lucia.privada@secret.example",
        phone="+54-9-11-5555-8888",
        location="City, Country",
        website="https://luciaprivada.dev",
        social_networks=[
            SocialNetworkEntry(
                network="LinkedIn",
                url_or_handle="https://linkedin.com/in/lucia-privada-secret",
            ),
            SocialNetworkEntry(network="GitHub", url_or_handle="luciaprivada-gh"),
        ],
    )
    save_user_contact(env, "lucia", contact)

    track = _make_spanish_track(max_pages=2)
    facts = _make_spanish_facts()
    offer = _make_offer()
    captured_prompts: list[str] = []
    expected_draft = _make_translated_english_draft(track)

    def fake_runner(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        captured_prompts.append(argv[8])
        return subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=expected_draft.model_dump_json(),
            stderr="",
        )

    client = HermesClient(config=HermesConfig(provider="hermes"), runner=fake_runner)
    direct_prompt = client._build_skill_prompt(
        "cv-tailor-rendercv",
        offer,
        track,
        facts,
        target_language="en",
    )
    client.tailor_cv(offer, track, facts, target_language="en")

    assert len(captured_prompts) == 1
    for prompt in (direct_prompt, captured_prompts[0]):
        assert '"target_language": "en"' in prompt
        assert '"max_pages": 2' in prompt
        assert track.purpose in prompt
        for secret in (
            contact.full_name,
            contact.email,
            contact.phone,
            contact.location,
            contact.website,
            "lucia-privada-secret",
            "luciaprivada-gh",
        ):
            assert secret not in prompt

    # Mock tailor propagates cert.url and accepts target_language
    mock_client = HermesClient(config=HermesConfig(provider="mock"))
    mock_draft = mock_client.tailor_cv(offer, track, facts, target_language="en")
    assert mock_draft.certifications[0].url == "https://aws.amazon.com/verification/cert-123"


def test_qa_gate_allow_translation_permits_valid_translation_and_blocks_mutations() -> None:
    track = _make_spanish_track()
    facts = _make_spanish_facts()
    translated = _make_translated_english_draft(track)

    # Strict mode rejects translated role/degree/cert.name/proficiency
    strict_report = validate_tailored_cv(translated, facts, track, allow_translation=False)
    assert strict_report.passed is False
    assert any(v.code == "IMMUTABLE_FIELD_MUTATED" for v in strict_report.violations)

    # Translation-aware mode approves translated role/degree/area/proficiency/cert/category
    trans_report = validate_tailored_cv(translated, facts, track, allow_translation=True)
    assert trans_report.passed is True
    assert trans_report.violations == []
    assert_tailored_cv_valid(translated, facts, track, allow_translation=True)


@pytest.mark.parametrize(
    ("mutator_name", "expected_code"),
    [
        ("evidence_id", "UNKNOWN_EVIDENCE_ID"),
        ("organization", "IMMUTABLE_FIELD_MUTATED"),
        ("institution", "IMMUTABLE_FIELD_MUTATED"),
        ("start_date", "IMMUTABLE_FIELD_MUTATED"),
        ("end_date", "IMMUTABLE_FIELD_MUTATED"),
        ("cert_url", "IMMUTABLE_FIELD_MUTATED"),
        ("cert_issuer", "IMMUTABLE_FIELD_MUTATED"),
        ("cert_date", "IMMUTABLE_FIELD_MUTATED"),
        ("unauthorized_skill", "UNAUTHORIZED_SKILL"),
        ("hallucinated_metric_99", "HALLUCINATED_METRIC"),
    ],
)
def test_qa_gate_allow_translation_rejects_immutable_mutations_and_hallucinations(
    mutator_name: str,
    expected_code: str,
) -> None:
    track = _make_spanish_track()
    facts = _make_spanish_facts()
    draft = _make_translated_english_draft(track)

    if mutator_name == "evidence_id":
        draft.experience[0].evidence_id = "EVIDENCE:EXP-FAKE-99"
    elif mutator_name == "organization":
        draft.experience[0].organization = "North Cloud Inc."
    elif mutator_name == "institution":
        draft.education[0].institution = "MIT"
    elif mutator_name == "start_date":
        draft.experience[0].start_date = "2019-01"
    elif mutator_name == "end_date":
        draft.experience[0].end_date = "present"
    elif mutator_name == "cert_url":
        draft.certifications[0].url = "https://evil.example/fake-cert"
    elif mutator_name == "cert_issuer":
        draft.certifications[0].issuer = "Google Cloud"
    elif mutator_name == "cert_date":
        draft.certifications[0].date = "2025-01"
    elif mutator_name == "unauthorized_skill":
        draft.skills[0].items.append("Kubernetes")
    elif mutator_name == "hallucinated_metric_99":
        draft.experience[0].highlights[0].text = "Cut API p95 latency by 99% through SQL indexing."

    with pytest.raises(CvHallucinationError) as exc_info:
        assert_tailored_cv_valid(draft, facts, track, allow_translation=True)
    assert any(v.code == expected_code for v in exc_info.value.violations)


def test_build_rendercv_yaml_dict_links_cert_url_underline_and_social_networks() -> None:
    track = _make_spanish_track(underline_links=True)
    facts = _make_spanish_facts()
    draft = HermesClient(config=HermesConfig(provider="mock")).tailor_cv(
        _make_offer(), track, facts, target_language="es"
    )
    contact = UserContactProfile(
        full_name="Lucía Gómez",
        email="lucia@example.org",
        location="Remoto",
        website="https://luciagomez.dev",
        social_networks=[
            SocialNetworkEntry(
                network="LinkedIn",
                url_or_handle="https://www.linkedin.com/in/lucia-gomez/",
            ),
            SocialNetworkEntry(network="GitHub", url_or_handle="https://github.com/luciagomez"),
            SocialNetworkEntry(
                network="Portfolio",
                url_or_handle="https://portfolio.luciagomez.dev",
            ),
        ],
    )

    yaml_dict = build_rendercv_yaml_dict(
        draft,
        track,
        target_language="es",
        contact=contact,
    )

    # Validates cleanly against RenderCV v2 schema (including custom network Portfolio)
    validated = RenderCVModel.model_validate(yaml_dict)
    assert validated.design.links.underline is True
    assert yaml_dict["design"]["links"]["underline"] is True

    # Certification with URL rendered as Markdown link [Nombre](url)
    cert_bullets = [
        item["bullet"]
        for sec_entries in yaml_dict["cv"]["sections"].values()
        if isinstance(sec_entries, list)
        for item in sec_entries
        if isinstance(item, dict) and "bullet" in item
    ]
    assert any(
        "[Arquitecto Cloud Asociado](https://aws.amazon.com/verification/cert-123)" in b
        for b in cert_bullets
    )

    # Recognized social networks normalized + custom network routed to custom_connections
    socials = yaml_dict["cv"].get("social_networks", [])
    assert {"network": "LinkedIn", "username": "lucia-gomez"} in socials
    assert {"network": "GitHub", "username": "luciagomez"} in socials
    customs = yaml_dict["cv"].get("custom_connections", [])
    assert any(
        c["placeholder"] == "Portfolio" and c["url"] == "https://portfolio.luciagomez.dev"
        for c in customs
    )

    # Respects underline_links=False as well
    track_no_underline = _make_spanish_track(underline_links=False)
    yaml_no_underline = build_rendercv_yaml_dict(draft, track_no_underline, target_language="en")
    assert yaml_no_underline["design"]["links"]["underline"] is False


def test_render_template_preview_pdf_offline_zero_ai_and_enforces_one_page_compaction(
    tmp_path: Path,
) -> None:
    abundant_facts = _make_abundant_facts()
    track_1p = _make_spanish_track(max_pages=1, underline_links=True)
    track_2p = _make_spanish_track(max_pages=2, underline_links=True)
    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=tmp_path,
        JOBHUNTER_DB_PATH=tmp_path / "jobs.sqlite",
        LLM_PROVIDER="hermes",
        HERMES_BIN="nonexistent-hermes-binary-must-not-be-called",
    )
    user = UserProfile(user_id="lucia", display_name="Lucía")
    contact = UserContactProfile(
        full_name="Lucía Gómez",
        email="lucia@example.org",
        phone="+1-415-555-2671",
        location="Remoto",
        website="https://luciagomez.dev",
        social_networks=[
            SocialNetworkEntry(network="LinkedIn", url_or_handle="https://linkedin.com/in/lucia-g"),
            SocialNetworkEntry(network="Portfolio", url_or_handle="https://portfolio.lucia.dev"),
        ],
    )
    bundle_2p = RuntimeBundle(
        env=env,
        config=AppYamlConfig(hermes=HermesConfig(provider="hermes")),
        master_facts=abundant_facts,
        tracks={track_2p.track_id: track_2p},
        user=user,
    )
    pdf_2p = tmp_path / "preview_2p.pdf"
    art_2p = render_template_preview_pdf(
        bundle_2p,
        track_id=track_2p.track_id,
        output_pdf_path=pdf_2p,
        language="es",
        contact=contact,
    )
    assert pdf_2p.is_file()
    assert pdf_2p.read_bytes()[:5] == b"%PDF-"
    assert count_pdf_pages(pdf_2p) >= 2
    assert art_2p.page_count == count_pdf_pages(pdf_2p)

    # Now with max_pages=1, compaction must bring the same abundant CV down to <= 1 page
    bundle_1p = RuntimeBundle(
        env=env,
        config=AppYamlConfig(hermes=HermesConfig(provider="hermes")),
        master_facts=abundant_facts,
        tracks={track_1p.track_id: track_1p},
        user=user,
    )
    pdf_1p = tmp_path / "preview_1p.pdf"
    art_1p = render_template_preview_pdf(
        bundle_1p,
        track_id=track_1p.track_id,
        output_pdf_path=pdf_1p,
        language="es",
        contact=contact,
    )
    assert pdf_1p.is_file()
    assert pdf_1p.read_bytes()[:5] == b"%PDF-"
    assert count_pdf_pages(pdf_1p) <= 1
    assert art_1p.page_count <= 1


def test_prepare_tailored_cv_for_job_both_languages_generates_es_and_en_pdfs_and_persists_variants(
    tmp_path: Path,
) -> None:
    track = _make_spanish_track(max_pages=1)
    facts = _make_spanish_facts()
    db_path = tmp_path / "jobs.sqlite"
    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=tmp_path,
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="hermes",
    )
    user = UserProfile(user_id="lucia", display_name="Lucía")
    contact = UserContactProfile(
        full_name="Lucía Gómez",
        email="lucia@example.org",
        location="Remoto",
        social_networks=[
            SocialNetworkEntry(network="GitHub", url_or_handle="luciagomez"),
        ],
    )
    save_user_contact(env, user.user_id, contact)

    bundle = RuntimeBundle(
        env=env,
        config=AppYamlConfig(hermes=HermesConfig(provider="hermes", model_provider="opencode-go")),
        master_facts=facts,
        tracks={track.track_id: track},
        user=user,
        user_dir=tmp_path / "users" / user.user_id,
    )
    offer = _make_offer()
    run_ingestion_pipeline(
        bundle,
        dry_run=False,
        ingestors=[StaticTestIngestor("public-json-api", [offer])],
    )

    spanish_draft = HermesClient(config=HermesConfig(provider="mock")).tailor_cv(
        offer, track, facts, target_language="es"
    )
    english_draft = _make_translated_english_draft(track)
    requested_langs: list[str] = []

    def bilingual_hermes_runner(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        prompt = argv[8]
        assert "lucia@example.org" not in prompt
        assert "Lucía Gómez" not in prompt
        if '"target_language": "en"' in prompt:
            requested_langs.append("en")
            out = english_draft.model_dump_json()
        else:
            requested_langs.append("es")
            out = spanish_draft.model_dump_json()
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout=out, stderr="")

    hermes_client = HermesClient.from_bundle(bundle, runner=bilingual_hermes_runner)
    prepared = prepare_tailored_cv_for_job(
        bundle,
        job_id=1,
        track_id=track.track_id,
        language="both",
        client=hermes_client,
    )

    assert requested_langs == ["es", "en"]
    assert set(prepared.variants.keys()) == {"es", "en"}
    es_pdf = prepared.variants["es"].pdf_path
    en_pdf = prepared.variants["en"].pdf_path
    assert es_pdf.name.endswith("_es.pdf")
    assert en_pdf.name.endswith("_en.pdf")
    assert es_pdf.is_file() and es_pdf.read_bytes()[:5] == b"%PDF-"
    assert en_pdf.is_file() and en_pdf.read_bytes()[:5] == b"%PDF-"
    assert prepared.variants["es"].page_count <= 1
    assert prepared.variants["en"].page_count <= 1

    conn = connect_db(db_path)
    try:
        row = conn.execute(
            "SELECT status, cv_pdf_path, cv_variants_json FROM applications "
            "WHERE user_id = ? AND job_id = 1 AND track_id = ?;",
            (user.user_id, track.track_id),
        ).fetchone()
        assert row is not None
        assert row["status"] == "prepared"
        assert row["cv_pdf_path"] == str(prepared.pdf_path)
        variants_saved = json.loads(row["cv_variants_json"])
        assert variants_saved == {"es": str(es_pdf), "en": str(en_pdf)}
    finally:
        conn.close()


def test_qa_gate_translation_blocks_empty_inventions_blanks_and_headline_metrics() -> None:
    track = _make_spanish_track()
    facts = _make_spanish_facts()
    facts.experience[0].location = ""
    facts.education[0].area = ""
    facts.languages[0].proficiency = ""

    # 1. Inventing values for empty master_facts fields must fail even under translation
    for mutator in ("location", "area", "proficiency"):
        draft = _make_translated_english_draft(track)
        draft.experience[0].location = "Remote" if mutator == "location" else ""
        draft.education[0].area = "Computer Science" if mutator == "area" else ""
        draft.languages[0].proficiency = "Native" if mutator == "proficiency" else ""

        report = validate_tailored_cv(draft, facts, track, allow_translation=True)
        assert report.passed is False, f"Expected failure when inventing empty {mutator}"
        assert any(v.code == "IMMUTABLE_FIELD_MUTATED" for v in report.violations)

    # 2. Whitespace-only values must fail when allow_blank_actual=False
    facts_full = _make_spanish_facts()
    blank_role_draft = _make_translated_english_draft(track)
    blank_role_draft.experience[0].role = "   "
    report_blank = validate_tailored_cv(blank_role_draft, facts_full, track, allow_translation=True)
    assert report_blank.passed is False
    assert any(
        v.code == "IMMUTABLE_FIELD_MUTATED" and v.field_path == "experience[0].role"
        for v in report_blank.violations
    )

    # 3. Hallucinated metrics/years in draft.headline must fail
    headline_draft = _make_translated_english_draft(track)
    headline_draft.headline = "Senior Engineer · 12+ years"
    report_headline = validate_tailored_cv(
        headline_draft, facts_full, track, allow_translation=True
    )
    assert report_headline.passed is False
    assert any(
        v.code == "HALLUCINATED_METRIC" and v.field_path == "headline"
        for v in report_headline.violations
    )


@pytest.mark.parametrize(
    ("phone", "website", "email"),
    [
        ("11 5555-1234", "miportfolio.dev", "candidate@example.org"),
        ("+1 555 0100", "not a url", "invalido"),
    ],
)
def test_render_validated_cv_pdf_degrades_nonstandard_pii_cleanly_without_audit_leak(
    tmp_path: Path,
    phone: str,
    website: str,
    email: str,
) -> None:
    track = _make_spanish_track()
    facts = _make_spanish_facts()
    draft = HermesClient(config=HermesConfig(provider="mock")).tailor_cv(
        _make_offer(), track, facts, target_language="es"
    )
    contact = UserContactProfile(
        full_name="Candidate Demo",
        email=email,
        phone=phone,
        location="City, Country",
        website=website,
        social_networks=[
            SocialNetworkEntry(network="GitHub", url_or_handle="candidate-demo"),
        ],
    )
    pdf_path = tmp_path / "degraded.pdf"
    audit_path = tmp_path / "audit_no_pii.yaml"
    artifact = render_validated_cv_pdf(
        draft,
        master_facts=facts,
        track=track,
        output_pdf_path=pdf_path,
        contact=contact,
        target_language="es",
        yaml_audit_path=audit_path,
    )
    assert artifact.pdf_path == pdf_path
    assert pdf_path.is_file()
    assert pdf_path.read_bytes()[:5] == b"%PDF-"

    audit_text = audit_path.read_text(encoding="utf-8")
    for secret in ("Candidate Demo", email, phone, website, "candidate-demo", "custom_connections"):
        assert secret not in audit_text

    # Project URL is rendered as a clickable Markdown link
    assert "[LedgerSync](https://github.com/example/ledgersync)" in audit_text


def test_rendercv_runner_cli_loads_contact_via_user_id_and_autodetect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import yaml

    data_dir = tmp_path / "data"
    user_dir = data_dir / "users" / "candidate-a"
    tracks_dir = user_dir / "tracks"
    tracks_dir.mkdir(parents=True)

    track = _make_spanish_track()
    facts = _make_spanish_facts()
    draft = HermesClient(config=HermesConfig(provider="mock")).tailor_cv(
        _make_offer(), track, facts, target_language="es"
    )

    facts_path = user_dir / "master_facts.yaml"
    track_path = tracks_dir / f"{track.track_id}.yaml"
    draft_path = tmp_path / "draft.json"
    facts_path.write_text(
        yaml.safe_dump(facts.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    track_path.write_text(
        yaml.safe_dump(track.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    draft_path.write_text(draft.model_dump_json(), encoding="utf-8")

    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=data_dir / "config.yaml",
        JOBHUNTER_DB_PATH=data_dir / "jobs.sqlite",
        LLM_PROVIDER="mock",
    )
    contact = UserContactProfile(
        full_name="Candidate CLI",
        email="cli.candidate@example.org",
        phone="11 5555-1234",
        location="City, Country",
        website="cliportfolio.example.org",
        social_networks=[SocialNetworkEntry(network="GitHub", url_or_handle="cli-candidate")],
    )
    save_user_contact(env, "candidate-a", contact)
    monkeypatch.setenv("JOBHUNTER_DATA_DIR", str(data_dir))

    # 1. Explicit --user-id loads user's contact.yaml and renders cleanly
    out_explicit = tmp_path / "cli_explicit.pdf"
    rc1 = rendercv_main(
        [
            "--draft",
            str(draft_path),
            "--master-facts",
            str(facts_path),
            "--track",
            str(track_path),
            "--user-id",
            "candidate-a",
            "--target-language",
            "es",
            "--output-pdf",
            str(out_explicit),
        ]
    )
    assert rc1 == 0
    assert out_explicit.is_file()
    assert out_explicit.read_bytes()[:5] == b"%PDF-"

    # 2. Without --user-id, autodetects contact.yaml alongside --master-facts
    captured: list[dict[str, object]] = []
    real_render = render_validated_cv_pdf

    def spy_render(*args: object, **kwargs: object) -> object:
        captured.append(dict(kwargs))
        return real_render(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("app.backend.cv_engine.rendercv_runner.render_validated_cv_pdf", spy_render)

    out_auto = tmp_path / "cli_auto.pdf"
    rc2 = rendercv_main(
        [
            "--draft",
            str(draft_path),
            "--master-facts",
            str(facts_path),
            "--track",
            str(track_path),
            "--target-language",
            "es",
            "--output-pdf",
            str(out_auto),
        ]
    )
    assert rc2 == 0
    assert out_auto.is_file()
    assert out_auto.read_bytes()[:5] == b"%PDF-"
    assert len(captured) == 1
    loaded_contact = captured[0].get("contact")
    assert isinstance(loaded_contact, UserContactProfile)
    assert loaded_contact.full_name == "Candidate CLI"
    assert loaded_contact.email == "cli.candidate@example.org"

    # 3. Without --user-id and without sibling contact.yaml, derives user_id from users/<id>/
    user_b_dir = data_dir / "users" / "candidate-b"
    user_b_dir.mkdir(parents=True)
    facts_b_path = user_b_dir / "master_facts.yaml"
    facts_b_path.write_text(facts_path.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv("USER_CANDIDATE_B_CANDIDATE_FULL_NAME", "Derived User B")
    monkeypatch.setenv("USER_CANDIDATE_B_CANDIDATE_EMAIL", "derived.b@example.org")

    out_derived = tmp_path / "cli_derived.pdf"
    rc3 = rendercv_main(
        [
            "--draft",
            str(draft_path),
            "--master-facts",
            str(facts_b_path),
            "--track",
            str(track_path),
            "--target-language",
            "es",
            "--output-pdf",
            str(out_derived),
        ]
    )
    assert rc3 == 0
    assert out_derived.is_file()
    assert out_derived.read_bytes()[:5] == b"%PDF-"
    assert len(captured) == 2
    derived_contact = captured[1].get("contact")
    assert isinstance(derived_contact, UserContactProfile)
    assert derived_contact.full_name == "Derived User B"
    assert derived_contact.email == "derived.b@example.org"


def test_education_deduplicates_redundant_area_and_degree() -> None:
    track = _make_spanish_track(max_pages=1)
    draft = TailoredCvDraft(
        track_id=track.track_id,
        headline="Backend Developer",
        education=[
            TailoredEducationItem(
                evidence_id="EVIDENCE:EDU-01",
                institution="UBA (FIUBA)",
                degree="Ingeniería Informática",
                area="Ingeniería Informática",
                start_date="2024-01",
                end_date="present",
            ),
            TailoredEducationItem(
                evidence_id="EVIDENCE:EDU-02",
                institution="Escuela Técnica Otto Krause",
                degree="Técnico en Electrónica",
                area="Electrónica",
                start_date="2017-01",
                end_date="2022-01",
            ),
            TailoredEducationItem(
                evidence_id="EVIDENCE:EDU-03",
                institution="Universidad Nacional",
                degree="Licenciatura",
                area="Ciencias de la Computación",
                start_date="2018-03",
                end_date="2023-12",
            ),
        ],
    )
    yaml_dict = build_rendercv_yaml_dict(draft, track, target_language="es")
    edu_entries = yaml_dict["cv"]["sections"]["Educación"]
    assert edu_entries[0] == {
        "institution": "UBA (FIUBA)",
        "area": "Ingeniería Informática",
        "start_date": "2024-01",
        "end_date": "present",
    }
    assert edu_entries[1] == {
        "institution": "Escuela Técnica Otto Krause",
        "area": "Técnico en Electrónica",
        "start_date": "2017-01",
        "end_date": "2022-01",
    }
    assert edu_entries[2]["degree"] == "Licenciatura"
    assert edu_entries[2]["area"] == "Ciencias de la Computación"
    RenderCVModel.model_validate(yaml_dict)


def test_all_rendercv_themes_produce_stable_readable_layout_without_broken_degree_column() -> None:
    from rendercv.schema.models.design.built_in_design import available_themes

    draft = TailoredCvDraft(
        track_id="backend-cloud",
        headline="Desarrollador Backend",
        summary=[TailoredTextClaim(evidence_id="EVIDENCE:SUM-01", text="Resumen profesional.")],
        education=[
            TailoredEducationItem(
                evidence_id="EVIDENCE:EDU-01",
                institution="Universidad Nacional",
                degree="Licenciatura",
                area="Ciencias de la Computación",
                start_date="2018-03",
                end_date="2023-12",
            )
        ],
    )
    for theme in available_themes:
        base_track = _make_spanish_track(max_pages=1)
        track = base_track.model_copy(
            update={"cv_settings": base_track.cv_settings.model_copy(update={"theme": theme})}
        )
        for compact_level in (0, 1):
            yaml_dict = build_rendercv_yaml_dict(
                draft,
                track,
                target_language="es",
                compact_level=compact_level,
            )
            validated = RenderCVModel.model_validate(yaml_dict)
            assert validated.design.page.show_top_note is False
            assert validated.design.page.show_footer is False
            assert validated.design.sections.show_time_spans_in == []
            assert validated.design.templates.education_entry.degree_column is None
            body_pt = float(str(validated.design.typography.font_size.body).removesuffix("pt"))
            assert body_pt >= 9.5, (
                f"Theme {theme} level {compact_level} crushed body to {body_pt}pt"
            )


def test_very_long_cv_prefers_clean_multipage_over_crushed_8pt_font(tmp_path: Path) -> None:
    experiences = [
        ExperienceEntry(
            evidence_id=f"EVIDENCE:EXP-{idx:02d}",
            organization=f"Empresa Tecnológica {idx} S.A.",
            role="Ingeniero de Software Backend Senior",
            start_date=f"20{10 + idx:02d}-01",
            end_date=f"20{11 + idx:02d}-12",
            location="Buenos Aires, Argentina",
            tags=["tech"],
            highlights=[
                ExperienceHighlight(
                    evidence_id=f"EVIDENCE:EXP-{idx:02d}-H{h}",
                    text=(
                        f"Diseñó y operó microservicios críticos de alta disponibilidad "
                        f"mejorando la latencia p95 en {20 + idx + h}% sobre PostgreSQL, "
                        f"Docker, colas distribuidas y pipelines automatizados de observabilidad."
                    ),
                    metrics=[f"{20 + idx + h}%", "p95"],
                )
                for h in range(1, 6)
            ],
        )
        for idx in range(1, 11)
    ]
    long_facts = MasterFacts(
        summary_facts=[
            SummaryFact(
                evidence_id="EVIDENCE:SUM-01",
                statement="Ingeniero backend con amplia experiencia en sistemas distribuidos.",
                tags=["tech"],
            )
        ],
        experience=experiences,
        education=[
            EducationEntry(
                evidence_id="EVIDENCE:EDU-01",
                institution="Universidad de Buenos Aires",
                degree="Ingeniería Informática",
                area="Ingeniería Informática",
                start_date="2015-03",
                end_date="2020-12",
                tags=["tech"],
            )
        ],
    )
    track = _make_spanish_track(max_pages=1).model_copy(
        update={
            "cv_settings": CvSettings(
                locale="es",
                theme="engineeringresumes",
                max_pages=1,
                evidence_tags=["tech"],
            )
        }
    )
    client = HermesClient(config=HermesConfig(provider="mock"))
    offer = JobOffer(
        source_id="public-json-api",
        external_id="long-cv-job",
        dedup_hash=compute_dedup_hash("public-json-api", "Backend", "Acme", "https://acme.test/1"),
        title="Backend Engineer",
        company="Acme",
        url="https://acme.test/1",
        description_raw="Python SQL Docker",
    )
    draft = client.tailor_cv(offer, track, long_facts, target_language="es")
    pdf_out = tmp_path / "long_clean.pdf"
    audit_yaml = tmp_path / "long_clean_audit.yaml"

    artifact = render_validated_cv_pdf(
        draft,
        master_facts=long_facts,
        track=track,
        output_pdf_path=pdf_out,
        target_language="es",
        yaml_audit_path=audit_yaml,
    )
    assert pdf_out.is_file()
    assert pdf_out.read_bytes()[:5] == b"%PDF-"
    assert artifact.page_count >= 2
    assert count_pdf_pages(pdf_out) == artifact.page_count
    audit_text = audit_yaml.read_text(encoding="utf-8")
    assert "8pt" not in audit_text
    assert "9.5pt" in audit_text
