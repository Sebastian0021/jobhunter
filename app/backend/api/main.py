"""FastAPI application factory and routes for job-hunter."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Response, status

from app.backend.api.schemas import (
    ApplicationsListResponse,
    HealthLivenessResponse,
    JobDetailResponse,
    JobsListResponse,
    ScraperHealthResponse,
    TracksListResponse,
)
from app.backend.api.service import (
    get_job_detail,
    get_scraper_health,
    list_applications,
    list_jobs,
    list_track_summaries,
)
from app.backend.llm.hermes_client import HermesClient
from app.shared.config import EnvSettings, PiiSettings, RuntimeBundle, load_runtime_bundle
from app.shared.contracts import ApplicationStatus, ScoreGrade

DEFAULT_FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def create_app(
    env: EnvSettings | None = None,
    *,
    pii: PiiSettings | None = None,
    client_factory: Callable[[RuntimeBundle], HermesClient] | None = None,
    frontend_dist_dir: Path | None = None,
) -> FastAPI:
    """Create a FastAPI instance dynamically loading 0..N tracks without PII leakage."""
    _ = (pii, client_factory, frontend_dist_dir)  # Wired in Task 3 actions & static SPA hosting

    def _bundle() -> RuntimeBundle:
        return load_runtime_bundle(env)

    fastapi_app = FastAPI(
        title="job-hunter API",
        version="0.1.0",
        description=(
            "Self-hosted human-in-the-loop multi-profile job search, anti-hallucination "
            "CV tailoring, and application tracking operational API."
        ),
    )

    @fastapi_app.get(
        "/health",
        response_model=HealthLivenessResponse,
        tags=["health"],
    )
    def health_liveness() -> HealthLivenessResponse:
        return HealthLivenessResponse()

    @fastapi_app.get(
        "/health/scrapers",
        response_model=ScraperHealthResponse,
        tags=["health"],
    )
    def health_scrapers(
        response: Response,
        strict: Annotated[
            bool,
            Query(description="Return HTTP 503 when an enabled ingestor failed on its latest run."),
        ] = False,
    ) -> ScraperHealthResponse:
        report = get_scraper_health(_bundle())
        if strict and not report.healthy:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return report

    @fastapi_app.get(
        "/api/tracks",
        response_model=TracksListResponse,
        tags=["tracks"],
    )
    def api_list_tracks() -> TracksListResponse:
        return list_track_summaries(_bundle())

    @fastapi_app.get(
        "/api/jobs",
        response_model=JobsListResponse,
        tags=["jobs"],
    )
    def api_list_jobs(
        track_id: Annotated[str | None, Query()] = None,
        prefilter_only: Annotated[bool, Query()] = True,
        grade: Annotated[ScoreGrade | None, Query()] = None,
        application_status: Annotated[ApplicationStatus | None, Query()] = None,
        search: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> JobsListResponse:
        try:
            return list_jobs(
                _bundle(),
                track_id=track_id,
                prefilter_only=prefilter_only,
                grade=grade,
                application_status=application_status,
                search=search,
                limit=limit,
                offset=offset,
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc

    @fastapi_app.get(
        "/api/jobs/{job_id}",
        response_model=JobDetailResponse,
        tags=["jobs"],
    )
    def api_get_job_detail(
        job_id: int,
        track_id: Annotated[str | None, Query()] = None,
    ) -> JobDetailResponse:
        try:
            return get_job_detail(_bundle(), job_id=job_id, track_id=track_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc

    @fastapi_app.get(
        "/api/applications",
        response_model=ApplicationsListResponse,
        tags=["applications"],
    )
    def api_list_applications(
        track_id: Annotated[str | None, Query()] = None,
        application_status: Annotated[ApplicationStatus | None, Query(alias="status")] = None,
    ) -> ApplicationsListResponse:
        try:
            return list_applications(
                _bundle(),
                track_id=track_id,
                status=application_status,
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc

    return fastapi_app


app = create_app()
