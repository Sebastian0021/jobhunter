import pytest
from pydantic import ValidationError

from app.shared.contracts import (
    ApplicationRecord,
    ApplicationStatus,
    AppYamlConfig,
    AtsScoreOutput,
    JobMatch,
    JobOffer,
    MasterFacts,
    ModelTaskRole,
    OpenCodeModelsConfig,
    SalaryExpectation,
    ScoreGrade,
    ScraperRun,
    ScraperRunStatus,
    TailoredCvDraft,
    TrackProfile,
    UtcExclusionWindow,
)


def test_track_profile_accepts_arbitrary_dynamic_slugs() -> None:
    tech = TrackProfile(
        schema_version=1,
        track_id="backend-systems",
        display_name="Backend Systems",
        enabled=True,
        target_roles=["Backend Engineer"],
        cv_settings={
            "locale": "en",
            "theme": "classic",
            "max_pages": 1,
            "evidence_tags": ["tech"],
        },
    )
    non_tech = TrackProfile(
        schema_version=1,
        track_id="hospitality-frontdesk",
        display_name="Hospitality Front Desk",
        enabled=True,
        target_roles=["Front Desk Coordinator"],
        cv_settings={
            "locale": "es",
            "theme": "sb2nov",
            "max_pages": 1,
            "evidence_tags": ["ops"],
        },
    )
    assert tech.track_id == "backend-systems"
    assert non_tech.track_id == "hospitality-frontdesk"


@pytest.mark.parametrize("bad_slug", ["TrackA", "my role", "bad_slug", "-leading", ""])
def test_track_profile_rejects_invalid_slug(bad_slug: str) -> None:
    with pytest.raises(ValidationError):
        TrackProfile(schema_version=1, track_id=bad_slug, display_name="Test")


def test_salary_expectation_rejects_inverted_range() -> None:
    valid = SalaryExpectation(min=1000, max=2000, currency="USD", period="monthly")
    assert valid.min == 1000

    with pytest.raises(ValidationError):
        SalaryExpectation(min=3000, max=2000, currency="USD", period="monthly")


def test_master_facts_forbids_pii_extra_fields() -> None:
    with pytest.raises(ValidationError):
        MasterFacts.model_validate(
            {
                "schema_version": 1,
                "email": "private@example.com",
                "phone": "+1-555-0100",
            }
        )


def test_master_facts_enforces_evidence_id_format_and_uniqueness() -> None:
    facts = MasterFacts.model_validate(
        {
            "schema_version": 1,
            "summary_facts": [
                {"evidence_id": "EVIDENCE:SUMMARY-01", "statement": "Fact", "tags": ["tech"]}
            ],
            "experience": [
                {
                    "evidence_id": "EVIDENCE:EXP-01",
                    "organization": "Example Org",
                    "role": "Specialist",
                    "start_date": "2023-01",
                    "end_date": "present",
                    "highlights": [
                        {
                            "evidence_id": "EVIDENCE:EXP-01-H1",
                            "text": "Improved throughput by 25%",
                            "metrics": ["25%"],
                        }
                    ],
                }
            ],
        }
    )
    assert facts.all_evidence_ids() == {
        "EVIDENCE:SUMMARY-01",
        "EVIDENCE:EXP-01",
        "EVIDENCE:EXP-01-H1",
    }

    with pytest.raises(ValidationError):
        MasterFacts.model_validate(
            {
                "schema_version": 1,
                "summary_facts": [{"evidence_id": "BAD-ID", "statement": "Fact", "tags": []}],
            }
        )

    with pytest.raises(ValidationError):
        MasterFacts.model_validate(
            {
                "schema_version": 1,
                "summary_facts": [
                    {"evidence_id": "EVIDENCE:DUP-01", "statement": "A", "tags": []},
                    {"evidence_id": "EVIDENCE:DUP-01", "statement": "B", "tags": []},
                ],
            }
        )


@pytest.mark.parametrize(
    "bad_model",
    [
        "opencode-go/glm-5.3#fast",
        "opencode/deepseek-v4.1-fast",
        "opencode-go/kimi-k3.1:FAST",
    ],
)
def test_opencode_models_rejects_fast_variants(bad_model: str) -> None:
    with pytest.raises(ValidationError):
        OpenCodeModelsConfig(scoring=bad_model)


def test_opencode_models_defaults_match_zdr_adr() -> None:
    models = OpenCodeModelsConfig()
    assert models.extraction == "opencode/deepseek-v4.1-flash-free"
    assert models.scoring == "opencode-go/glm-5.3#high"
    assert models.tailoring == "opencode-go/kimi-k3.1-pro#high"
    assert models.optimizer == "opencode-go/qwen4-max#high"
    assert models.telegram_chat == "opencode-go/deepseek-v4.1-flash#low"


def test_utc_window_rejects_invalid_time_order_or_day() -> None:
    valid = UtcExclusionWindow(days=["mon", "fri"], start_utc="01:00", end_utc="04:00")
    assert valid.days == ["mon", "fri"]

    with pytest.raises(ValidationError):
        UtcExclusionWindow(days=["mon"], start_utc="10:00", end_utc="06:00")

    with pytest.raises(ValidationError):
        UtcExclusionWindow(days=["funday"], start_utc="01:00", end_utc="04:00")


def test_pipeline_and_config_contracts() -> None:
    offer = JobOffer(
        source_id="public-json-api",
        external_id="job-42",
        dedup_hash="abc123",
        title="Operations Coordinator",
        company="Example Corp",
        url="https://example.org/jobs/42",
        description_raw="Coordinate daily operations.",
    )
    match = JobMatch(
        job_id=1,
        track_id="hospitality-frontdesk",
        prefilter_passed=True,
        score_grade=ScoreGrade.A,
        score_numeric=92.5,
        ats_keywords_matched=["operations"],
        ats_keywords_missing=[],
    )
    app_record = ApplicationRecord(
        job_id=1,
        track_id="hospitality-frontdesk",
        status=ApplicationStatus.APPLIED,
    )
    run = ScraperRun(
        ingestor_id="public-json-api",
        status=ScraperRunStatus.SUCCESS,
        items_fetched=10,
        items_new=3,
    )
    cfg = AppYamlConfig()

    assert offer.source_id == "public-json-api"
    assert match.score_grade == ScoreGrade.A
    assert app_record.status == ApplicationStatus.APPLIED
    assert run.status == ScraperRunStatus.SUCCESS
    assert cfg.schema_version == 1


def test_model_task_role_and_ats_score_output_strict_validation() -> None:
    models = OpenCodeModelsConfig()
    assert models.for_role(ModelTaskRole.SCORING) == "opencode-go/glm-5.3#high"
    assert models.for_role(ModelTaskRole.TAILORING) == "opencode-go/kimi-k3.1-pro#high"

    score = AtsScoreOutput(
        score_grade=ScoreGrade.B,
        score_numeric=81.5,
        ats_keywords_matched=["python", "fastapi"],
        ats_keywords_missing=["docker"],
        rationale="Strong backend alignment with minor containerization gap.",
    )
    assert score.score_grade == ScoreGrade.B

    with pytest.raises(ValidationError):
        AtsScoreOutput.model_validate(
            {
                "score_grade": "A",
                "score_numeric": 95,
                "rationale": "ok",
                "unexpected_pii": "secret@example.org",
            }
        )


def test_tailored_cv_draft_requires_evidence_ids_and_forbids_pii_fields() -> None:
    draft = TailoredCvDraft.model_validate(
        {
            "track_id": "backend-systems",
            "headline": "Backend Engineer",
            "summary": [
                {
                    "evidence_id": "EVIDENCE:SUMMARY-TECH-01",
                    "text": "Built and maintained REST APIs for distributed services.",
                }
            ],
            "experience": [
                {
                    "evidence_id": "EVIDENCE:EXP-TECH-01",
                    "organization": "Northstar Ledger Labs",
                    "role": "Backend Engineer",
                    "start_date": "2022-03",
                    "end_date": "2025-01",
                    "location": "Remote",
                    "highlights": [
                        {
                            "evidence_id": "EVIDENCE:EXP-TECH-01-H1",
                            "text": "Reduced API p95 latency by 35% via query indexing.",
                        }
                    ],
                }
            ],
            "skills": [
                {
                    "evidence_id": "EVIDENCE:SKILL-TECH-01",
                    "category": "Backend",
                    "items": ["Python", "SQLite", "FastAPI"],
                }
            ],
            "form_answers": {"introduction": "Focused on reliable APIs."},
        }
    )
    assert draft.track_id == "backend-systems"
    assert draft.experience[0].highlights[0].evidence_id == "EVIDENCE:EXP-TECH-01-H1"

    # PII fields like name, email, phone must be strictly forbidden on TailoredCvDraft
    for forbidden_key in ("name", "email", "phone"):
        with pytest.raises(ValidationError):
            TailoredCvDraft.model_validate(
                {
                    "track_id": "backend-systems",
                    forbidden_key: "leaked-value",
                }
            )
