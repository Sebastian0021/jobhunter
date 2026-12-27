"""API request/response contracts composed directly from app.shared.contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from app.shared.contracts import (
    ApplicationStatus,
    CvSettings,
    SalaryExpectation,
    ScoreGrade,
    ScraperRunStatus,
    StrictModel,
    TrackSlug,
    WorkMode,
)


class HealthLivenessResponse(StrictModel):
    status: Literal["ok"] = "ok"


class IngestorHealthItem(StrictModel):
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


class ScraperHealthResponse(StrictModel):
    status: Literal["ok", "idle", "degraded"]
    healthy: bool
    active_tracks: int = Field(default=0, ge=0)
    total_jobs: int = Field(default=0, ge=0)
    ingestors: list[IngestorHealthItem] = Field(default_factory=list)


class TrackSummary(StrictModel):
    track_id: TrackSlug
    display_name: str
    enabled: bool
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


class TracksListResponse(StrictModel):
    tracks: list[TrackSummary] = Field(default_factory=list)


class TrackMatchView(StrictModel):
    job_id: int = Field(ge=1)
    track_id: TrackSlug
    prefilter_passed: bool = False
    score_grade: ScoreGrade | None = None
    score_numeric: float | None = Field(default=None, ge=0, le=100)
    ats_keywords_matched: list[str] = Field(default_factory=list)
    ats_keywords_missing: list[str] = Field(default_factory=list)
    rationale: str | None = None
    scored_at: datetime | None = None


class ApplicationSummaryView(StrictModel):
    job_id: int = Field(ge=1)
    track_id: TrackSlug
    status: ApplicationStatus
    has_cv_pdf: bool = False
    cv_download_url: str | None = None
    form_answers: dict[str, str] = Field(default_factory=dict)
    notes: str | None = None
    applied_at: datetime | None = None
    updated_at: datetime


class JobSummaryView(StrictModel):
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


class JobListItem(StrictModel):
    job: JobSummaryView
    match: TrackMatchView | None = None
    application: ApplicationSummaryView | None = None


class JobsListResponse(StrictModel):
    total: int = Field(default=0, ge=0)
    items: list[JobListItem] = Field(default_factory=list)


class JobDetailResponse(StrictModel):
    job: JobSummaryView
    description_raw: str
    matches: list[TrackMatchView] = Field(default_factory=list)
    applications: list[ApplicationSummaryView] = Field(default_factory=list)


class KanbanApplicationItem(StrictModel):
    job: JobSummaryView
    match: TrackMatchView | None = None
    application: ApplicationSummaryView


class ApplicationsListResponse(StrictModel):
    total: int = Field(default=0, ge=0)
    items: list[KanbanApplicationItem] = Field(default_factory=list)


class BatchScoreRequest(StrictModel):
    limit: int = Field(default=25, ge=1, le=200)


class BatchScoreResponse(StrictModel):
    scored_matches: int = Field(default=0, ge=0)


class QaViolationView(StrictModel):
    code: str
    field_path: str
    message: str


class CvHallucinationErrorResponse(StrictModel):
    detail: str
    violations: list[QaViolationView] = Field(default_factory=list)


class PrepareCvResponse(StrictModel):
    application: ApplicationSummaryView
    cv_download_url: str
    form_answers: dict[str, str] = Field(default_factory=dict)
    evidence_ids_used: list[str] = Field(default_factory=list)


class ApplicationUpdateRequest(StrictModel):
    status: ApplicationStatus
    notes: str | None = None
    form_answers: dict[str, str] | None = None
