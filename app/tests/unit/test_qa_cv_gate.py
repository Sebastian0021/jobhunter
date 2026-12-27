from __future__ import annotations

from pathlib import Path

import pytest

from app.backend.cv_engine.qa_cv_gate import (
    CvHallucinationError,
    assert_tailored_cv_valid,
    validate_tailored_cv,
)
from app.backend.ingestors.base import compute_dedup_hash
from app.backend.llm.hermes_client import HermesClient
from app.shared.config import load_master_facts, load_tracks
from app.shared.contracts import HermesConfig, JobOffer, TailoredCvDraft, TailoredTextClaim

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


def _make_valid_tech_draft() -> TailoredCvDraft:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    client = HermesClient(config=HermesConfig(provider="mock"))
    offer = JobOffer(
        source_id="public-json-api",
        external_id="j-1",
        dedup_hash=compute_dedup_hash(
            "public-json-api",
            "Backend Engineer",
            "Acme",
            "https://example.org/j-1",
        ),
        title="Backend Engineer",
        company="Acme",
        url="https://example.org/j-1",
        description_raw="Python, SQL, FastAPI backend role.",
    )
    return client.tailor_cv(offer, tracks["backend-systems"], facts)


def test_qa_gate_passes_valid_rephrased_draft_preserving_facts_and_metrics() -> None:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    draft = _make_valid_tech_draft()
    # Legitimate rewording keeping exact metric (35% and p95)
    draft.experience[0].highlights[
        0
    ].text = "Cut API p95 response latency by 35% using query indexing and caching."

    report = validate_tailored_cv(draft, facts, tracks["backend-systems"])
    assert report.passed is True
    assert report.violations == []
    assert_tailored_cv_valid(draft, facts, tracks["backend-systems"])


def test_qa_gate_rejects_unknown_or_cross_parent_evidence_id() -> None:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    draft = _make_valid_tech_draft()
    draft.experience[0].highlights[0].evidence_id = "EVIDENCE:INVENTED-99"

    report = validate_tailored_cv(draft, facts, tracks["backend-systems"])
    assert report.passed is False
    assert any(v.code == "UNKNOWN_EVIDENCE_ID" for v in report.violations)


def test_qa_gate_rejects_cross_track_tag_contamination() -> None:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    draft = _make_valid_tech_draft()
    # Inject a real hospitality fact into the backend-systems draft
    draft.summary.append(
        TailoredTextClaim(
            evidence_id="EVIDENCE:SUMMARY-HOSP-01",
            text="Coordinated front-desk check-ins, scheduling, and multilingual guest support.",
        )
    )
    report = validate_tailored_cv(draft, facts, tracks["backend-systems"])
    assert report.passed is False
    assert any(v.code == "CROSS_TRACK_EVIDENCE" for v in report.violations)


@pytest.mark.parametrize(
    ("mutated_field", "mutated_value"),
    [
        ("organization", "Google DeepMind"),
        ("role", "Principal Staff Distributed Architect"),
        ("start_date", "2019-01"),
        ("end_date", "present"),
    ],
)
def test_qa_gate_rejects_mutated_immutable_experience_fields(
    mutated_field: str,
    mutated_value: str,
) -> None:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    draft = _make_valid_tech_draft()
    setattr(draft.experience[0], mutated_field, mutated_value)

    report = validate_tailored_cv(draft, facts, tracks["backend-systems"])
    assert report.passed is False
    assert any(v.code == "IMMUTABLE_FIELD_MUTATED" for v in report.violations)


def test_qa_gate_rejects_unauthorized_hallucinated_skill() -> None:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    draft = _make_valid_tech_draft()
    draft.skills[0].items.append("Kubernetes")

    report = validate_tailored_cv(draft, facts, tracks["backend-systems"])
    assert report.passed is False
    assert any(v.code == "UNAUTHORIZED_SKILL" for v in report.violations)


def test_qa_gate_rejects_inflated_or_invented_metrics_and_years() -> None:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    draft = _make_valid_tech_draft()
    # Master fact has 35%, draft inflates to 75% and adds 10+ years in summary
    draft.experience[0].highlights[0].text = "Reduced API p95 latency by 75% in production."
    draft.summary[0].text = "Backend engineer with 10+ years building REST APIs."

    with pytest.raises(CvHallucinationError) as exc_info:
        assert_tailored_cv_valid(draft, facts, tracks["backend-systems"])

    codes = {v.code for v in exc_info.value.violations}
    assert "HALLUCINATED_METRIC" in codes
    assert len(exc_info.value.violations) >= 2


def test_qa_gate_rejects_pii_leaked_into_draft_text() -> None:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    draft = _make_valid_tech_draft()
    draft.form_answers["introduction"] = "Contact me at candidate@example.org or +1-415-555-2671."

    report = validate_tailored_cv(draft, facts, tracks["backend-systems"])
    assert report.passed is False
    assert any(v.code == "PII_LEAK_DETECTED" for v in report.violations)
