"""API request/response contracts composed directly from app.shared.contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import ConfigDict, Field

from app.shared.contracts import (
    ApplicationStatus,
    CvLanguageOption,
    CvSettings,
    ExperienceLevel,
    FormAnswers,
    LexicalMatchBreakdown,
    LexicalScoringConfig,
    SalaryExpectation,
    ScoreGrade,
    ScraperRunStatus,
    StrictModel,
    TrackColorKey,
    TrackSlug,
    WorkMode,
)


class ApiModel(StrictModel):
    """API contract base: defaulted fields are always serialized, so mark them required."""

    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)


class HealthLivenessResponse(ApiModel):
    status: Literal["ok"] = "ok"
    version: str


class IngestorHealthItem(ApiModel):
    ingestor_id: str
    ingestor_type: str
    enabled: bool
    last_status: ScraperRunStatus | None = None
    last_started_at: datetime | None = None
    last_finished_at: datetime | None = None
    items_fetched: int = Field(default=0, ge=0)
    items_new: int = Field(default=0, ge=0)
    error_message: str | None = None
    consecutive_errors: int = Field(default=0, ge=0)
    total_runs: int = Field(default=0, ge=0)


class ScraperHealthResponse(ApiModel):
    status: Literal["ok", "idle", "degraded"]
    healthy: bool
    active_tracks: int = Field(default=0, ge=0)
    total_jobs: int = Field(default=0, ge=0)
    ingestors: list[IngestorHealthItem] = Field(default_factory=list)


class UserSummary(ApiModel):
    user_id: TrackSlug
    display_name: str
    cv_enabled: bool = True
    default_max_active_days: int = Field(default=14, ge=1, le=365)
    tracks_count: int = Field(default=0, ge=0)
    active_tracks_count: int = Field(default=0, ge=0)
    matched_jobs_count: int = Field(default=0, ge=0)
    applications_count: int = Field(default=0, ge=0)


class UsersListResponse(ApiModel):
    users: list[UserSummary] = Field(default_factory=list)


class UserUpdateRequest(ApiModel):
    display_name: str | None = Field(default=None, min_length=1)
    cv_enabled: bool | None = None
    default_max_active_days: int | None = Field(default=None, ge=1, le=365)


class TrackSummary(ApiModel):
    track_id: TrackSlug
    display_name: str
    color: TrackColorKey | None = None
    purpose: str = ""
    enabled: bool
    is_default: bool = False
    cv_enabled: bool | None = None
    effective_cv_enabled: bool = True
    experience_level: ExperienceLevel = "any"
    ingestors: list[str] = Field(default_factory=list)
    target_roles: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    work_modes: list[WorkMode] = Field(default_factory=list)
    salary_expectation: SalaryExpectation = Field(default_factory=SalaryExpectation)
    availability: str = ""
    cv_settings: CvSettings = Field(default_factory=CvSettings)
    matched_jobs_count: int = Field(default=0, ge=0)
    scored_jobs_count: int = Field(default=0, ge=0)
    pending_score_count: int = Field(default=0, ge=0)
    applications_count: int = Field(default=0, ge=0)


class TracksListResponse(ApiModel):
    tracks: list[TrackSummary] = Field(default_factory=list)


class TrackMatchView(ApiModel):
    job_id: int = Field(ge=1)
    track_id: TrackSlug
    prefilter_passed: bool = False
    lexical_score: float | None = Field(default=None, ge=0, le=100)
    lexical_breakdown: LexicalMatchBreakdown | None = None
    score_grade: ScoreGrade | None = None
    score_numeric: float | None = Field(default=None, ge=0, le=100)
    ats_keywords_matched: list[str] = Field(default_factory=list)
    ats_keywords_missing: list[str] = Field(default_factory=list)
    rationale: str | None = None
    scored_at: datetime | None = None


class QaViolationView(ApiModel):
    code: str
    field_path: str
    message: str


class ApplicationSummaryView(ApiModel):
    job_id: int = Field(ge=1)
    track_id: TrackSlug
    status: ApplicationStatus
    has_cv_pdf: bool = False
    cv_download_url: str | None = None
    cv_variants: dict[str, str] = Field(default_factory=dict)
    cv_qa_warnings: dict[str, list[QaViolationView]] = Field(default_factory=dict)
    form_answers: dict[str, str] = Field(default_factory=dict)
    notes: str | None = None
    applied_at: datetime | None = None
    updated_at: datetime


class JobSummaryView(ApiModel):
    id: int = Field(ge=1)
    source_id: str
    external_id: str
    title: str
    company: str
    url: str
    location: str | None = None
    work_mode: WorkMode | None = None
    salary_min: float | None = Field(default=None, ge=0)
    salary_max: float | None = Field(default=None, ge=0)
    currency: str | None = None
    published_at: datetime | None = None
    ingested_at: datetime


class JobListItem(ApiModel):
    job: JobSummaryView
    match: TrackMatchView | None = None
    application: ApplicationSummaryView | None = None
    is_new: bool = False


class JobsListResponse(ApiModel):
    total: int = Field(default=0, ge=0)
    items: list[JobListItem] = Field(default_factory=list)


class JobDetailResponse(ApiModel):
    job: JobSummaryView
    description_raw: str
    contact_email: str | None = None
    matches: list[TrackMatchView] = Field(default_factory=list)
    applications: list[ApplicationSummaryView] = Field(default_factory=list)


class EnrichJobResponse(ApiModel):
    enriched: bool
    previous_length: int = Field(ge=0)
    new_length: int = Field(ge=0)
    recalculated_matches: int = Field(default=0, ge=0)
    detail: JobDetailResponse


class KanbanApplicationItem(ApiModel):
    job: JobSummaryView
    match: TrackMatchView | None = None
    application: ApplicationSummaryView


class ApplicationsListResponse(ApiModel):
    total: int = Field(default=0, ge=0)
    items: list[KanbanApplicationItem] = Field(default_factory=list)


class BatchScoreRequest(ApiModel):
    limit: int = Field(default=25, ge=1, le=200)


class BatchScoreResponse(ApiModel):
    scored_matches: int = Field(default=0, ge=0)


class CvHallucinationErrorResponse(ApiModel):
    detail: str
    violations: list[QaViolationView] = Field(default_factory=list)


class PrepareCvRequest(ApiModel):
    track_id: TrackSlug
    language: CvLanguageOption = "es"


class PrepareCvOptionsRequest(ApiModel):
    language: CvLanguageOption | None = None


class PrepareCvResponse(ApiModel):
    application: ApplicationSummaryView
    cv_download_url: str
    cv_variants: dict[str, str] = Field(default_factory=dict)
    page_counts: dict[str, int] = Field(default_factory=dict)
    form_answers: dict[str, str] = Field(default_factory=dict)
    evidence_ids_used: list[str] = Field(default_factory=list)
    qa_warnings: list[QaViolationView] = Field(default_factory=list)


class ApplicationUpdateRequest(ApiModel):
    status: ApplicationStatus
    notes: str | None = None
    form_answers: dict[str, str] | None = None


class LocationPresetView(ApiModel):
    id: str
    label: str
    description: str
    is_remote: bool = False
    synonyms: list[str] = Field(default_factory=list)
    portal_preview: dict[str, list[str]] = Field(default_factory=dict)


class TrackScoringConfigView(ApiModel):
    track_id: TrackSlug
    display_name: str
    color: TrackColorKey | None = None
    purpose: str = ""
    enabled: bool = False
    is_default: bool = False
    cv_enabled: bool | None = None
    effective_cv_enabled: bool = True
    experience_level: ExperienceLevel = "any"
    ingestors: list[str] = Field(default_factory=list)
    available_ingestors: list[str] = Field(default_factory=list)
    search_queries: list[str] = Field(default_factory=list)
    target_roles: list[str] = Field(default_factory=list)
    required_keywords: list[str] = Field(default_factory=list)
    preferred_keywords: list[str] = Field(default_factory=list)
    dealbreakers: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    location_presets: list[LocationPresetView] = Field(default_factory=list)
    work_modes: list[WorkMode] = Field(default_factory=list)
    salary_expectation: SalaryExpectation = Field(default_factory=SalaryExpectation)
    availability: str = ""
    form_answers: FormAnswers = Field(default_factory=FormAnswers)
    cv_settings: CvSettings = Field(default_factory=CvSettings)
    lexical_scoring: LexicalScoringConfig = Field(default_factory=LexicalScoringConfig)


class TrackScoringUpdateRequest(ApiModel):
    display_name: str | None = Field(default=None, min_length=1)
    color: TrackColorKey | None = None
    purpose: str | None = None
    enabled: bool | None = None
    is_default: bool | None = None
    cv_enabled: bool | None = None
    experience_level: ExperienceLevel | None = None
    ingestors: list[str] | None = None
    search_queries: list[str] = Field(default_factory=list)
    target_roles: list[str] = Field(default_factory=list)
    required_keywords: list[str] = Field(default_factory=list)
    preferred_keywords: list[str] = Field(default_factory=list)
    dealbreakers: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    work_modes: list[WorkMode] | None = None
    salary_expectation: SalaryExpectation | None = None
    availability: str | None = None
    form_answers: FormAnswers | None = None
    cv_settings: CvSettings | None = None
    lexical_scoring: LexicalScoringConfig = Field(default_factory=LexicalScoringConfig)


class TrackScoringUpdateResponse(ApiModel):
    config: TrackScoringConfigView
    recalculated_matches: int = Field(default=0, ge=0)
    passed_matches: int = Field(default=0, ge=0)


class RejectJobRequest(ApiModel):
    track_id: TrackSlug | None = None


class RejectJobResponse(ApiModel):
    user_id: TrackSlug
    job_id: int = Field(ge=1)
    rejected: bool = True


class ManualOfferRequest(ApiModel):
    title: str = Field(min_length=1)
    company: str = Field(min_length=1)
    url: str = Field(min_length=1)
    description: str = ""
    location: str | None = None
    source_label: str = Field(default="manual", min_length=1)
    published_at: datetime | None = None
    track_id: TrackSlug | None = None


class CleanupRequest(ApiModel):
    track_id: TrackSlug | None = None
    max_days_override: int | None = Field(default=None, ge=1, le=365)


class CleanupResponse(ApiModel):
    user_id: TrackSlug
    removed_matches: int = Field(default=0, ge=0)
    removed_orphan_jobs: int = Field(default=0, ge=0)
    protected_kept: int = Field(default=0, ge=0)


class IngestRunRequest(ApiModel):
    track_id: TrackSlug | None = None
    track_ids: list[TrackSlug] | None = None
    ingestor_ids: list[str] | None = None
    clean_before: bool = True
    recalculate_after: bool = True


class IngestProgressEventView(ApiModel):
    stage: Literal[
        "cleaning",
        "scraping",
        "ingestor_done",
        "recalculating",
        "done",
        "error",
        "idle",
    ]
    message: str
    ingestor_id: str | None = None
    current: int = Field(default=0, ge=0)
    total: int = Field(default=0, ge=0)
    metrics: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime


class IngestRunStatusView(ApiModel):
    run_id: str | None = None
    user_id: TrackSlug
    status: Literal["idle", "running", "completed", "error"] = "idle"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    track_id: TrackSlug | None = None
    track_ids: list[TrackSlug] | None = None
    ingestor_ids: list[str] | None = None
    current: int = Field(default=0, ge=0)
    total: int = Field(default=0, ge=0)
    last_event: IngestProgressEventView | None = None
    events_count: int = Field(default=0, ge=0)
    error_message: str | None = None


class SummaryFactInput(ApiModel):
    evidence_id: str | None = None
    statement: str
    tags: list[str] = Field(default_factory=list)


class ExperienceHighlightInput(ApiModel):
    evidence_id: str | None = None
    text: str
    metrics: list[str] = Field(default_factory=list)


class ExperienceEntryInput(ApiModel):
    evidence_id: str | None = None
    organization: str
    role: str
    start_date: str
    end_date: str = "present"
    location: str = ""
    tags: list[str] = Field(default_factory=list)
    highlights: list[ExperienceHighlightInput] = Field(default_factory=list)


class EducationEntryInput(ApiModel):
    evidence_id: str | None = None
    institution: str
    degree: str
    area: str = ""
    start_date: str = ""
    end_date: str = ""
    tags: list[str] = Field(default_factory=list)


class SkillGroupInput(ApiModel):
    evidence_id: str | None = None
    category: str
    items: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class CertificationEntryInput(ApiModel):
    evidence_id: str | None = None
    name: str
    issuer: str = ""
    date: str = ""
    url: str = ""
    tags: list[str] = Field(default_factory=list)


class LanguageEntryInput(ApiModel):
    evidence_id: str | None = None
    language: str
    proficiency: str = ""


class ProjectEntryInput(ApiModel):
    evidence_id: str | None = None
    name: str
    summary: str = ""
    url: str = ""
    tags: list[str] = Field(default_factory=list)
    highlights: list[ExperienceHighlightInput] = Field(default_factory=list)


class MasterFactsUpdateRequest(ApiModel):
    schema_version: Literal[1] = 1
    summary_facts: list[SummaryFactInput] = Field(default_factory=list)
    experience: list[ExperienceEntryInput] = Field(default_factory=list)
    education: list[EducationEntryInput] = Field(default_factory=list)
    skills: list[SkillGroupInput] = Field(default_factory=list)
    certifications: list[CertificationEntryInput] = Field(default_factory=list)
    languages: list[LanguageEntryInput] = Field(default_factory=list)
    projects: list[ProjectEntryInput] = Field(default_factory=list)


UpdateKindLiteral = Literal["none", "patch", "minor", "major"]
UpdateJobStatusLiteral = Literal["idle", "running", "restarting", "completed", "error"]


class UpdateCheckView(ApiModel):
    current_version: str
    target_version: str
    current_commit: str
    target_commit: str
    remote: str
    branch: str
    update_kind: UpdateKindLiteral
    update_available: bool
    working_tree_clean: bool
    can_apply: bool
    requires_major_confirm: bool
    block_reason: str | None = None
    changelog_notes: str = ""
    checked_at: str


class UpdateApplyRequest(ApiModel):
    allow_major: bool = False


class UpdateStatusView(ApiModel):
    status: UpdateJobStatusLiteral = "idle"
    current_version: str | None = None
    target_version: str | None = None
    update_kind: UpdateKindLiteral | None = None
    started_at: str | None = None
    finished_at: str | None = None
    pid: int | None = None
    log_tail: str = ""
    error_message: str | None = None
