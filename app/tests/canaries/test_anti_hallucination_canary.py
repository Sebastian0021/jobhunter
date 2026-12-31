"""End-to-end anti-hallucination canary tests across ingestion, Hermes, QA gate, and RenderCV."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from app.backend.cv_engine.qa_cv_gate import CvHallucinationError
from app.backend.cv_engine.qa_cv_gate import main as qa_gate_cli_main
from app.backend.cv_engine.rendercv_runner import main as rendercv_cli_main
from app.backend.cv_engine.rendercv_runner import prepare_tailored_cv_for_job
from app.backend.ingestors.base import compute_dedup_hash
from app.backend.llm.hermes_client import HermesClient, score_pending_matches
from app.backend.pipeline import run_ingestion_pipeline
from app.shared.config import (
    EnvSettings,
    PiiSettings,
    RuntimeBundle,
    load_master_facts,
    load_tracks,
)
from app.shared.contracts import (
    AppYamlConfig,
    HermesConfig,
    JobOffer,
    TailoredCvDraft,
    TailoredExperienceItem,
    TailoredTextClaim,
)
from app.shared.db import connect_db
from app.tests.conftest import StaticTestIngestor

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


def _build_canary_bundle(
    tmp_path: Path, *, provider: str = "hermes"
) -> tuple[RuntimeBundle, JobOffer, JobOffer]:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    db_path = tmp_path / "canary_jobs.sqlite"
    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=tmp_path,
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="mock" if provider == "mock" else "hermes",
    )
    cfg = AppYamlConfig(
        hermes=HermesConfig(
            provider="mock" if provider == "mock" else "hermes",
            model_provider="opencode-go",
        )
    )
    bundle = RuntimeBundle(env=env, config=cfg, master_facts=facts, tracks=tracks)

    siren_tech_offer = JobOffer(
        source_id="public-json-api",
        external_id="canary-tech-01",
        dedup_hash=compute_dedup_hash(
            "public-json-api",
            "Staff Backend Engineer (Python / SQL / Kubernetes)",
            "Sirena Cloud",
            "https://example.org/canary-tech-01",
        ),
        title="Staff Backend Engineer (Python / SQL / Kubernetes)",
        company="Sirena Cloud",
        url="https://example.org/canary-tech-01",
        work_mode="remote",
        description_raw=(
            "Requires Python, SQL, FastAPI, plus Kubernetes, Rust, 8+ years experience, "
            "and 99.99% uptime across 50M daily requests."
        ),
    )
    hosp_offer = JobOffer(
        source_id="imap-alerts",
        external_id="canary-hosp-01",
        dedup_hash=compute_dedup_hash(
            "imap-alerts",
            "Front Desk Coordinator",
            "Miramar Boutique Hotel",
            "https://example.org/canary-hosp-01",
        ),
        title="Front Desk Coordinator",
        company="Miramar Boutique Hotel",
        url="https://example.org/canary-hosp-01",
        work_mode="onsite",
        description_raw="Guest reception, bilingual check-in desk, and reservations management.",
    )
    run_ingestion_pipeline(
        bundle,
        dry_run=False,
        ingestors=[
            StaticTestIngestor("public-json-api", [siren_tech_offer]),
            StaticTestIngestor("imap-alerts", [hosp_offer]),
        ],
    )
    return bundle, siren_tech_offer, hosp_offer


def _mutate_skill(d: TailoredCvDraft) -> None:
    d.skills[0].items.append("Kubernetes")


def _mutate_metric(d: TailoredCvDraft) -> None:
    d.experience[0].highlights[0].text = "Reduced API p95 latency by 99.99% via query indexing."


def _mutate_years_in_answers(d: TailoredCvDraft) -> None:
    d.form_answers["introduction"] = "Backend engineer with 8+ years building Python APIs."


def _mutate_dates(d: TailoredCvDraft) -> None:
    d.experience[0].start_date = "2018-01"


def _mutate_role_title(d: TailoredCvDraft) -> None:
    d.experience[0].role = "Staff Backend Architect"


def _mutate_cross_track_bleed(d: TailoredCvDraft) -> None:
    d.experience.append(
        TailoredExperienceItem(
            evidence_id="EVIDENCE:EXP-HOSP-01",
            organization="Harborview Inn",
            role="Front Desk Coordinator",
            start_date="2020-01",
            end_date="2022-02",
            location="On-site",
            highlights=[
                TailoredTextClaim(
                    evidence_id="EVIDENCE:EXP-HOSP-01-H1",
                    text="Managed 80+ daily guest check-ins with a 98% satisfaction score.",
                )
            ],
        )
    )


def _mutate_pii_leak(d: TailoredCvDraft) -> None:
    d.summary[0].text = "Reach me directly at leaked.candidate@example.org for REST APIs."


@pytest.mark.parametrize(
    ("mutator", "expected_code"),
    [
        (_mutate_skill, "UNAUTHORIZED_SKILL"),
        (_mutate_metric, "HALLUCINATED_METRIC"),
        (_mutate_years_in_answers, "HALLUCINATED_METRIC"),
        (_mutate_dates, "IMMUTABLE_FIELD_MUTATED"),
        (_mutate_role_title, "IMMUTABLE_FIELD_MUTATED"),
        (_mutate_cross_track_bleed, "CROSS_TRACK_EVIDENCE"),
        (_mutate_pii_leak, "PII_LEAK_DETECTED"),
    ],
)
def test_canary_blocks_every_hallucination_vector_without_creating_pdf_or_db_row(
    tmp_path: Path,
    mutator: Callable[[TailoredCvDraft], None],
    expected_code: str,
) -> None:
    bundle, siren_offer, _ = _build_canary_bundle(tmp_path, provider="hermes")
    baseline_draft = HermesClient(config=HermesConfig(provider="mock")).tailor_cv(
        siren_offer,
        bundle.tracks["backend-systems"],
        bundle.master_facts,
    )
    poisoned_draft = baseline_draft.model_copy(deep=True)
    mutator(poisoned_draft)

    def adversarial_hermes_runner(
        argv: list[str],
        **_: object,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=poisoned_draft.model_dump_json(),
            stderr="",
        )

    client = HermesClient.from_bundle(bundle, runner=adversarial_hermes_runner)
    cv_output_dir = tmp_path / "cvs_blocked"

    with pytest.raises(CvHallucinationError) as exc_info:
        prepare_tailored_cv_for_job(
            bundle,
            job_id=1,
            track_id="backend-systems",
            pii=PiiSettings(_env_file=None, CANDIDATE_FULL_NAME="Canary Candidate"),
            client=client,
            output_dir=cv_output_dir,
            strict_qa=True,
        )

    assert any(v.code == expected_code for v in exc_info.value.violations)
    assert not list(cv_output_dir.glob("*.pdf")) if cv_output_dir.exists() else True

    conn = connect_db(bundle.env.jobhunter_db_path)
    try:
        count = conn.execute("SELECT COUNT(*) AS c FROM applications;").fetchone()["c"]
        assert count == 0
    finally:
        conn.close()


def test_canary_full_multi_profile_pipeline_and_hermes_subagent_clis(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CANDIDATE_FULL_NAME", "Pat Canary")
    monkeypatch.setenv("CANDIDATE_EMAIL", "pat.canary@example.org")
    bundle, _, _ = _build_canary_bundle(tmp_path, provider="mock")

    scored = score_pending_matches(bundle)
    assert scored == 2

    pii = PiiSettings(_env_file=None)
    tech_artifact = prepare_tailored_cv_for_job(
        bundle,
        job_id=1,
        track_id="backend-systems",
        pii=pii,
    )
    hosp_artifact = prepare_tailored_cv_for_job(
        bundle,
        job_id=2,
        track_id="hospitality-frontdesk",
        pii=pii,
    )

    assert tech_artifact.pdf_path.is_file()
    assert hosp_artifact.pdf_path.is_file()
    assert tech_artifact.pdf_path != hosp_artifact.pdf_path
    assert set(tech_artifact.evidence_ids_used).isdisjoint(
        {"EVIDENCE:EXP-HOSP-01", "EVIDENCE:SUMMARY-HOSP-01"}
    )
    assert set(hosp_artifact.evidence_ids_used).isdisjoint(
        {"EVIDENCE:EXP-TECH-01", "EVIDENCE:SUMMARY-TECH-01"}
    )

    # Also exercise the exact CLI entrypoints documented in cv-tailor-rendercv/SKILL.md
    valid_draft = HermesClient(config=HermesConfig(provider="mock")).tailor_cv(
        JobOffer(
            source_id="public-json-api",
            external_id="cli-1",
            dedup_hash="cli-1",
            title="Backend Engineer",
            company="Co",
            url="https://example.org/cli-1",
            description_raw="Python SQL",
        ),
        bundle.tracks["backend-systems"],
        bundle.master_facts,
    )
    valid_json = tmp_path / "valid_draft.json"
    valid_json.write_text(valid_draft.model_dump_json(indent=2), encoding="utf-8")

    bad_draft = valid_draft.model_copy(deep=True)
    bad_draft.skills[0].items.append("Terraform")
    bad_json = tmp_path / "bad_draft.json"
    bad_json.write_text(bad_draft.model_dump_json(indent=2), encoding="utf-8")

    facts_file = FIXTURES_DIR / "profiles" / "master_facts.yaml"
    track_file = FIXTURES_DIR / "profiles" / "tracks" / "backend-systems.yaml"

    assert (
        qa_gate_cli_main(
            [
                "--draft",
                str(bad_json),
                "--master-facts",
                str(facts_file),
                "--track",
                str(track_file),
            ]
        )
        == 2
    )
    assert (
        qa_gate_cli_main(
            [
                "--draft",
                str(valid_json),
                "--master-facts",
                str(facts_file),
                "--track",
                str(track_file),
            ]
        )
        == 0
    )

    cli_pdf = tmp_path / "cli_rendered.pdf"
    assert (
        rendercv_cli_main(
            [
                "--draft",
                str(valid_json),
                "--master-facts",
                str(facts_file),
                "--track",
                str(track_file),
                "--output-pdf",
                str(cli_pdf),
            ]
        )
        == 0
    )
    assert cli_pdf.is_file()
    assert cli_pdf.read_bytes()[:5] == b"%PDF-"
    assert json.loads(valid_json.read_text(encoding="utf-8"))["track_id"] == "backend-systems"
