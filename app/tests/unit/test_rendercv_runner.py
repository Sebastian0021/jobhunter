from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app.backend.cv_engine.qa_cv_gate import CvHallucinationError
from app.backend.cv_engine.rendercv_runner import (
    RenderCvExecutionError,
    build_rendercv_yaml_dict,
    normalize_rendercv_locale,
    prepare_tailored_cv_for_job,
    render_validated_cv_pdf,
)
from app.backend.ingestors.base import compute_dedup_hash
from app.backend.llm.hermes_client import HermesClient
from app.backend.pipeline import run_ingestion_pipeline
from app.shared.config import (
    EnvSettings,
    PiiSettings,
    RuntimeBundle,
    load_master_facts,
    load_tracks,
)
from app.shared.contracts import AppYamlConfig, HermesConfig, JobOffer
from app.shared.db import connect_db
from app.tests.conftest import StaticTestIngestor

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


def test_normalize_rendercv_locale_handles_iso_bcp47_and_empty() -> None:
    assert normalize_rendercv_locale("") is None
    assert normalize_rendercv_locale("en") == "english"
    assert normalize_rendercv_locale("es-AR") == "spanish"
    assert normalize_rendercv_locale("pt_BR") == "portuguese"
    assert normalize_rendercv_locale("spanish") == "spanish"

    with pytest.raises(RenderCvExecutionError, match="Unsupported RenderCV locale"):
        normalize_rendercv_locale("klingon")


def test_render_validated_cv_pdf_generates_offline_pdfs_for_heterogeneous_tracks_without_yaml_pii(
    tmp_path: Path,
) -> None:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    client = HermesClient(config=HermesConfig(provider="mock"))
    pii = PiiSettings(
        _env_file=None,
        CANDIDATE_FULL_NAME="Alex Candidate",
        CANDIDATE_EMAIL="alex.candidate@example.org",
        CANDIDATE_PHONE="+1-415-555-2671",
        CANDIDATE_LOCATION="Remote",
        CANDIDATE_WEBSITE="https://example.org",
    )

    for slug, role_title, source_id in (
        ("backend-systems", "Backend Engineer", "public-json-api"),
        ("hospitality-frontdesk", "Front Desk Coordinator", "imap-alerts"),
    ):
        track = tracks[slug]
        offer = JobOffer(
            source_id=source_id,
            external_id=f"job-{slug}",
            dedup_hash=compute_dedup_hash(
                source_id,
                role_title,
                "Example Org",
                f"https://example.org/{slug}",
            ),
            title=role_title,
            company="Example Org",
            url=f"https://example.org/{slug}",
            description_raw=f"Hiring {role_title}.",
        )
        draft = client.tailor_cv(offer, track, facts)
        yaml_dict = build_rendercv_yaml_dict(draft, track)
        serialized_yaml = json.dumps(yaml_dict)
        assert "Alex Candidate" not in serialized_yaml
        assert "alex.candidate@example.org" not in serialized_yaml
        assert "+1-415-555-2671" not in serialized_yaml

        pdf_out = tmp_path / slug / "tailored.pdf"
        audit_yaml = tmp_path / slug / "input_no_pii.yaml"
        artifact = render_validated_cv_pdf(
            draft,
            master_facts=facts,
            track=track,
            output_pdf_path=pdf_out,
            pii=pii,
            yaml_audit_path=audit_yaml,
        )

        assert artifact.pdf_path == pdf_out
        assert pdf_out.is_file()
        assert pdf_out.read_bytes()[:5] == b"%PDF-"
        assert pdf_out.stat().st_size > 5_000
        # Audit YAML written to disk must remain 100% free of candidate PII
        audit_text = audit_yaml.read_text(encoding="utf-8")
        assert "Alex Candidate" not in audit_text
        assert "alex.candidate@example.org" not in audit_text


def test_render_validated_cv_pdf_aborts_fail_closed_before_creating_pdf_on_hallucination(
    tmp_path: Path,
) -> None:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    client = HermesClient(config=HermesConfig(provider="mock"))
    offer = JobOffer(
        source_id="public-json-api",
        external_id="job-bad",
        dedup_hash=compute_dedup_hash(
            "public-json-api",
            "Backend Engineer",
            "Acme",
            "https://example.org/bad",
        ),
        title="Backend Engineer",
        company="Acme",
        url="https://example.org/bad",
        description_raw="Needs Go and Kubernetes.",
    )
    draft = client.tailor_cv(offer, tracks["backend-systems"], facts)
    draft.skills[0].items.append("Kubernetes")

    blocked_pdf = tmp_path / "must_not_exist.pdf"
    with pytest.raises(CvHallucinationError):
        render_validated_cv_pdf(
            draft,
            master_facts=facts,
            track=tracks["backend-systems"],
            output_pdf_path=blocked_pdf,
            pii=PiiSettings(_env_file=None, CANDIDATE_FULL_NAME="Alex Candidate"),
        )
    assert not blocked_pdf.exists()


def test_prepare_tailored_cv_for_job_uses_hermes_skill_and_persists_application(
    tmp_path: Path,
) -> None:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    db_path = tmp_path / "jobs.sqlite"
    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=tmp_path,
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="hermes",
    )
    bundle = RuntimeBundle(
        env=env,
        config=AppYamlConfig(hermes=HermesConfig(provider="hermes", model_provider="opencode-go")),
        master_facts=facts,
        tracks=tracks,
    )
    offer = JobOffer(
        source_id="public-json-api",
        external_id="job-202",
        dedup_hash=compute_dedup_hash(
            "public-json-api",
            "Backend Engineer",
            "Orbit Labs",
            "https://example.org/202",
        ),
        title="Backend Engineer",
        company="Orbit Labs",
        url="https://example.org/202",
        work_mode="remote",
        description_raw="Python and SQL backend APIs.",
    )
    run_ingestion_pipeline(
        bundle,
        dry_run=False,
        ingestors=[StaticTestIngestor("public-json-api", [offer])],
    )

    mock_draft = HermesClient(config=HermesConfig(provider="mock")).tailor_cv(
        offer,
        tracks["backend-systems"],
        facts,
    )
    seen_prompts: list[str] = []

    def fake_hermes_runner(
        argv: list[str],
        **_: object,
    ) -> subprocess.CompletedProcess[str]:
        assert argv[5] == "kimi-k3.1-pro"
        seen_prompts.append(argv[8])
        return subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=mock_draft.model_dump_json(),
            stderr="",
        )

    hermes_client = HermesClient.from_bundle(bundle, runner=fake_hermes_runner)
    pii = PiiSettings(_env_file=None, CANDIDATE_FULL_NAME="Alex Candidate")

    artifact = prepare_tailored_cv_for_job(
        bundle,
        job_id=1,
        track_id="backend-systems",
        pii=pii,
        client=hermes_client,
    )
    assert artifact.pdf_path.is_file()
    assert len(seen_prompts) == 1
    assert "cv-tailor-rendercv" in seen_prompts[0]
    assert "Alex Candidate" not in seen_prompts[0]

    conn = connect_db(db_path)
    try:
        app_row = conn.execute(
            "SELECT status, cv_pdf_path, form_answers_json FROM applications "
            "WHERE job_id = 1 AND track_id = 'backend-systems';"
        ).fetchone()
        assert app_row is not None
        assert app_row["status"] == "prepared"
        assert app_row["cv_pdf_path"] == str(artifact.pdf_path)
        assert "introduction" in json.loads(app_row["form_answers_json"])
    finally:
        conn.close()
