"""Single source of truth for job-hunter domain, evidence, and configuration contracts."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TRACK_SLUG_RE = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
EVIDENCE_ID_RE = r"^EVIDENCE:[A-Z0-9][A-Z0-9_-]*$"
HHMM_UTC_RE = r"^(?:[01]\d|2[0-3]):[0-5]\d$"
FORBIDDEN_FAST_MODEL_RE = re.compile(r"(?i)(?:^|[#:/_-])fast(?:$|[#:/_-])")
VALID_WEEKDAYS = frozenset({"mon", "tue", "wed", "thu", "fri", "sat", "sun"})

TrackSlug = Annotated[str, Field(pattern=TRACK_SLUG_RE)]
EvidenceId = Annotated[str, Field(pattern=EVIDENCE_ID_RE)]
UtcTimeStr = Annotated[str, Field(pattern=HHMM_UTC_RE)]


def _utc_now() -> datetime:
    return datetime.now(UTC)


class StrictModel(BaseModel):
    """Base model forbidding unexpected fields (protects YAML and PII boundaries)."""

    model_config = ConfigDict(extra="forbid")


class WorkMode(StrEnum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"


class SalaryPeriod(StrEnum):
    HOURLY = "hourly"
    MONTHLY = "monthly"
    YEARLY = "yearly"


class ScoreGrade(StrEnum):
    A = "A"
    B = "B"
    C = "C"
    D = "D"
    F = "F"


class ApplicationStatus(StrEnum):
    NEW = "new"
    SHORTLISTED = "shortlisted"
    PREPARED = "prepared"
    APPLIED = "applied"
    REPLIED = "replied"
    INTERVIEW = "interview"
    OFFER = "offer"
    REJECTED = "rejected"
    ARCHIVED = "archived"


class ScraperRunStatus(StrEnum):
    RUNNING = "running"
    SUCCESS = "success"
    ZERO_RESULTS = "zero_results"
    ERROR = "error"


class ModelTaskRole(StrEnum):
    EXTRACTION = "extraction"
    SCORING = "scoring"
    TAILORING = "tailoring"
    OPTIMIZER = "optimizer"
    TELEGRAM_CHAT = "telegram_chat"


# ---------------------------------------------------------------------------
# Dynamic multi-profile (1..N) search tracks
# ---------------------------------------------------------------------------


class SalaryExpectation(StrictModel):
    min: float | None = Field(default=None, ge=0)
    max: float | None = Field(default=None, ge=0)
    currency: str = ""
    period: SalaryPeriod = SalaryPeriod.MONTHLY

    @model_validator(mode="after")
    def _validate_bounds(self) -> SalaryExpectation:
        if self.min is not None and self.max is not None and self.min > self.max:
            msg = f"salary_expectation.min ({self.min}) cannot exceed max ({self.max})"
            raise ValueError(msg)
        return self


class CvSettings(StrictModel):
    locale: str = ""
    theme: str = "classic"
    max_pages: int = Field(default=1, ge=1, le=5)
    evidence_tags: list[str] = Field(default_factory=list)


class FormAnswers(StrictModel):
    introduction: str = ""
    salary_note: str = ""
    availability_note: str = ""


class TrackProfile(StrictModel):
    schema_version: Literal[1] = 1
    track_id: TrackSlug
    display_name: str = ""
    enabled: bool = False
    target_roles: list[str] = Field(default_factory=list)
    required_keywords: list[str] = Field(default_factory=list)
    preferred_keywords: list[str] = Field(default_factory=list)
    dealbreakers: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    work_modes: list[WorkMode] = Field(default_factory=list)
    salary_expectation: SalaryExpectation = Field(default_factory=SalaryExpectation)
    availability: str = ""
    cv_settings: CvSettings = Field(default_factory=CvSettings)
    ingestors: list[str] = Field(default_factory=list)
    form_answers: FormAnswers = Field(default_factory=FormAnswers)


# ---------------------------------------------------------------------------
# Immutable evidence bank (zero PII; strict [EVIDENCE:...] tagging)
# ---------------------------------------------------------------------------


class SummaryFact(StrictModel):
    evidence_id: EvidenceId
    statement: str
    tags: list[str] = Field(default_factory=list)


class ExperienceHighlight(StrictModel):
    evidence_id: EvidenceId
    text: str
    metrics: list[str] = Field(default_factory=list)


class ExperienceEntry(StrictModel):
    evidence_id: EvidenceId
    organization: str
    role: str
    start_date: str
    end_date: str = "present"
    location: str = ""
    tags: list[str] = Field(default_factory=list)
    highlights: list[ExperienceHighlight] = Field(default_factory=list)


class EducationEntry(StrictModel):
    evidence_id: EvidenceId
    institution: str
    degree: str
    area: str = ""
    start_date: str = ""
    end_date: str = ""
    tags: list[str] = Field(default_factory=list)


class SkillGroup(StrictModel):
    evidence_id: EvidenceId
    category: str
    items: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class CertificationEntry(StrictModel):
    evidence_id: EvidenceId
    name: str
    issuer: str = ""
    date: str = ""
    tags: list[str] = Field(default_factory=list)


class LanguageEntry(StrictModel):
    evidence_id: EvidenceId
    language: str
    proficiency: str = ""


class ProjectEntry(StrictModel):
    evidence_id: EvidenceId
    name: str
    summary: str = ""
    url: str = ""
    tags: list[str] = Field(default_factory=list)
    highlights: list[ExperienceHighlight] = Field(default_factory=list)


class MasterFacts(StrictModel):
    schema_version: Literal[1] = 1
    summary_facts: list[SummaryFact] = Field(default_factory=list)
    experience: list[ExperienceEntry] = Field(default_factory=list)
    education: list[EducationEntry] = Field(default_factory=list)
    skills: list[SkillGroup] = Field(default_factory=list)
    certifications: list[CertificationEntry] = Field(default_factory=list)
    languages: list[LanguageEntry] = Field(default_factory=list)
    projects: list[ProjectEntry] = Field(default_factory=list)

    def _iter_evidence_ids(self) -> list[str]:
        ids: list[str] = []
        ids.extend(item.evidence_id for item in self.summary_facts)
        for exp in self.experience:
            ids.append(exp.evidence_id)
            ids.extend(hl.evidence_id for hl in exp.highlights)
        ids.extend(item.evidence_id for item in self.education)
        ids.extend(item.evidence_id for item in self.skills)
        ids.extend(item.evidence_id for item in self.certifications)
        ids.extend(item.evidence_id for item in self.languages)
        for proj in self.projects:
            ids.append(proj.evidence_id)
            ids.extend(hl.evidence_id for hl in proj.highlights)
        return ids

    @model_validator(mode="after")
    def _validate_unique_evidence_ids(self) -> MasterFacts:
        seen: set[str] = set()
        duplicates: list[str] = []
        for eid in self._iter_evidence_ids():
            if eid in seen:
                duplicates.append(eid)
            seen.add(eid)
        if duplicates:
            msg = f"Duplicate evidence_id entries in master_facts: {sorted(set(duplicates))}"
            raise ValueError(msg)
        return self

    def all_evidence_ids(self) -> set[str]:
        return set(self._iter_evidence_ids())


# ---------------------------------------------------------------------------
# YAML operational configuration
# ---------------------------------------------------------------------------


class AppSettingsYaml(StrictModel):
    timezone: str = "UTC"
    default_currency: str = ""
    default_locale: str = ""
    data_dir: str = "./data"
    tracks_dir: str = "./data/profiles/tracks"
    master_facts_path: str = "./data/profiles/master_facts.yaml"


class UtcExclusionWindow(StrictModel):
    days: list[str] = Field(min_length=1)
    start_utc: UtcTimeStr
    end_utc: UtcTimeStr

    @field_validator("days")
    @classmethod
    def _validate_days(cls, value: list[str]) -> list[str]:
        normalized = [day.strip().lower() for day in value]
        invalid = [day for day in normalized if day not in VALID_WEEKDAYS]
        if invalid:
            msg = f"Invalid weekday names in excluded_utc_windows: {invalid}"
            raise ValueError(msg)
        return normalized

    @model_validator(mode="after")
    def _validate_window_order(self) -> UtcExclusionWindow:
        if self.start_utc >= self.end_utc:
            msg = f"start_utc ({self.start_utc}) must be earlier than end_utc ({self.end_utc})"
            raise ValueError(msg)
        return self


class SchedulerConfig(StrictModel):
    excluded_utc_windows: list[UtcExclusionWindow] = Field(
        default_factory=lambda: [
            UtcExclusionWindow(
                days=["mon", "tue", "wed", "thu", "fri"],
                start_utc="01:00",
                end_utc="04:00",
            ),
            UtcExclusionWindow(
                days=["mon", "tue", "wed", "thu", "fri"],
                start_utc="06:00",
                end_utc="10:00",
            ),
        ]
    )


class OpenCodeModelsConfig(StrictModel):
    extraction: str = "opencode/deepseek-v4.1-flash-free"
    scoring: str = "opencode-go/glm-5.3#high"
    tailoring: str = "opencode-go/kimi-k3.1-pro#high"
    optimizer: str = "opencode-go/qwen4-max#high"
    telegram_chat: str = "opencode-go/deepseek-v4.1-flash#low"

    @field_validator("extraction", "scoring", "tailoring", "optimizer", "telegram_chat")
    @classmethod
    def _reject_fast_variants(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            msg = "Model identifier cannot be empty"
            raise ValueError(msg)
        if FORBIDDEN_FAST_MODEL_RE.search(cleaned):
            msg = f"Forbidden Fast model variant configured: {cleaned!r}"
            raise ValueError(msg)
        return cleaned

    def for_role(self, role: ModelTaskRole) -> str:
        return str(getattr(self, role.value))


class OpenCodeConfig(StrictModel):
    provider: Literal["opencode", "mock"] = "opencode"
    timeout_seconds: int = Field(default=180, ge=5, le=900)
    models: OpenCodeModelsConfig = Field(default_factory=OpenCodeModelsConfig)


class IngestorConfig(StrictModel):
    id: TrackSlug
    type: str = Field(min_length=1)
    enabled: bool = False
    params: dict[str, Any] = Field(default_factory=dict)


class AppYamlConfig(StrictModel):
    schema_version: Literal[1] = 1
    app: AppSettingsYaml = Field(default_factory=AppSettingsYaml)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    opencode: OpenCodeConfig = Field(default_factory=OpenCodeConfig)
    ingestors: list[IngestorConfig] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Pipeline & tracking domain contracts
# ---------------------------------------------------------------------------


class JobOffer(BaseModel):
    source_id: str = Field(min_length=1)
    external_id: str = Field(min_length=1)
    dedup_hash: str = Field(min_length=1)
    title: str = Field(min_length=1)
    company: str = Field(min_length=1)
    url: str = Field(min_length=1)
    location: str | None = None
    work_mode: WorkMode | None = None
    salary_min: float | None = Field(default=None, ge=0)
    salary_max: float | None = Field(default=None, ge=0)
    currency: str | None = None
    description_raw: str
    published_at: datetime | None = None
    ingested_at: datetime = Field(default_factory=_utc_now)
    raw_payload: dict[str, Any] = Field(default_factory=dict)


class JobMatch(BaseModel):
    job_id: int = Field(ge=1)
    track_id: TrackSlug
    prefilter_passed: bool = False
    score_grade: ScoreGrade | None = None
    score_numeric: float | None = Field(default=None, ge=0, le=100)
    ats_keywords_matched: list[str] = Field(default_factory=list)
    ats_keywords_missing: list[str] = Field(default_factory=list)
    rationale: str | None = None
    scored_at: datetime | None = None


class ApplicationRecord(BaseModel):
    job_id: int = Field(ge=1)
    track_id: TrackSlug
    status: ApplicationStatus = ApplicationStatus.NEW
    cv_pdf_path: str | None = None
    form_answers: dict[str, str] = Field(default_factory=dict)
    notes: str | None = None
    applied_at: datetime | None = None
    updated_at: datetime = Field(default_factory=_utc_now)


class ScraperRun(BaseModel):
    ingestor_id: str = Field(min_length=1)
    status: ScraperRunStatus
    started_at: datetime = Field(default_factory=_utc_now)
    finished_at: datetime | None = None
    items_fetched: int = Field(default=0, ge=0)
    items_new: int = Field(default=0, ge=0)
    error_message: str | None = None


# ---------------------------------------------------------------------------
# Cognitive worker & anti-hallucination CV contracts (zero PII)
# ---------------------------------------------------------------------------


class AtsScoreOutput(StrictModel):
    score_grade: ScoreGrade
    score_numeric: float = Field(ge=0, le=100)
    ats_keywords_matched: list[str] = Field(default_factory=list)
    ats_keywords_missing: list[str] = Field(default_factory=list)
    rationale: str = Field(min_length=1)


class TailoredTextClaim(StrictModel):
    evidence_id: EvidenceId
    text: str = Field(min_length=1)


class TailoredExperienceItem(StrictModel):
    evidence_id: EvidenceId
    organization: str = Field(min_length=1)
    role: str = Field(min_length=1)
    start_date: str = Field(min_length=1)
    end_date: str = "present"
    location: str = ""
    highlights: list[TailoredTextClaim] = Field(default_factory=list)


class TailoredProjectItem(StrictModel):
    evidence_id: EvidenceId
    name: str = Field(min_length=1)
    summary: str = ""
    url: str = ""
    highlights: list[TailoredTextClaim] = Field(default_factory=list)


class TailoredEducationItem(StrictModel):
    evidence_id: EvidenceId
    institution: str = Field(min_length=1)
    degree: str = Field(min_length=1)
    area: str = ""
    start_date: str = ""
    end_date: str = ""


class TailoredSkillGroup(StrictModel):
    evidence_id: EvidenceId
    category: str = Field(min_length=1)
    items: list[str] = Field(default_factory=list)


class TailoredCertificationItem(StrictModel):
    evidence_id: EvidenceId
    name: str = Field(min_length=1)
    issuer: str = ""
    date: str = ""


class TailoredLanguageItem(StrictModel):
    evidence_id: EvidenceId
    language: str = Field(min_length=1)
    proficiency: str = ""


class TailoredCvDraft(StrictModel):
    track_id: TrackSlug
    headline: str = ""
    summary: list[TailoredTextClaim] = Field(default_factory=list)
    experience: list[TailoredExperienceItem] = Field(default_factory=list)
    projects: list[TailoredProjectItem] = Field(default_factory=list)
    education: list[TailoredEducationItem] = Field(default_factory=list)
    skills: list[TailoredSkillGroup] = Field(default_factory=list)
    certifications: list[TailoredCertificationItem] = Field(default_factory=list)
    languages: list[TailoredLanguageItem] = Field(default_factory=list)
    form_answers: dict[str, str] = Field(default_factory=dict)
