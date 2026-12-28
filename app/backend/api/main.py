"""FastAPI application factory and routes for job-hunter."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Body, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse

from app.backend.api.schemas import (
    ApplicationsListResponse,
    ApplicationUpdateRequest,
    BatchScoreRequest,
    BatchScoreResponse,
    CvHallucinationErrorResponse,
    HealthLivenessResponse,
    JobDetailResponse,
    JobsListResponse,
    KanbanApplicationItem,
    PrepareCvResponse,
    QaViolationView,
    ScraperHealthResponse,
    TrackMatchView,
    TrackScoringConfigView,
    TrackScoringUpdateRequest,
    TrackScoringUpdateResponse,
    TracksListResponse,
)
from app.backend.api.service import (
    get_job_detail,
    get_scraper_health,
    get_track_scoring_config,
    get_verified_cv_pdf_path,
    list_applications,
    list_jobs,
    list_track_summaries,
    prepare_cv_for_job_and_track,
    run_batch_scoring,
    score_single_job_for_track,
    update_track_scoring_config,
    upsert_application_for_job,
)
from app.backend.cv_engine.qa_cv_gate import CvHallucinationError
from app.backend.cv_engine.rendercv_runner import RenderCvExecutionError
from app.backend.llm.hermes_client import HermesClient, HermesExecutionError, LlmPolicyError
from app.hermes.profiles import PiiViolationError
from app.shared.config import EnvSettings, PiiSettings, RuntimeBundle, load_runtime_bundle
from app.shared.contracts import ApplicationStatus, ScoreGrade

DEFAULT_FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
_RESERVED_PREFIXES = ("api", "health")


@contextmanager
def _http_errors() -> Iterator[None]:
    """Translate domain exceptions from the service layer into HTTP errors."""
    try:
        yield
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PiiViolationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except LlmPolicyError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (HermesExecutionError, RenderCvExecutionError) as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


def _is_reserved_path(path: str) -> bool:
    head = path.split("/", 1)[0]
    return head in _RESERVED_PREFIXES


def create_app(
    env: EnvSettings | None = None,
    *,
    pii: PiiSettings | None = None,
    client_factory: Callable[[RuntimeBundle], HermesClient] | None = None,
    frontend_dist_dir: Path | None = None,
) -> FastAPI:
    """Create a FastAPI instance dynamically loading 0..N tracks without PII leakage."""
    dist_root = (frontend_dist_dir or DEFAULT_FRONTEND_DIST).resolve()

    def _bundle() -> RuntimeBundle:
        # Reloaded per request so tracks created by Hermes appear without restarting.
        return load_runtime_bundle(env)

    def _client(bundle: RuntimeBundle) -> HermesClient:
        if client_factory is not None:
            return client_factory(bundle)
        return HermesClient.from_bundle(bundle)

    fastapi_app = FastAPI(
        title="job-hunter API",
        version="0.1.0",
        description=(
            "Self-hosted human-in-the-loop multi-profile job search, anti-hallucination "
            "CV tailoring, and application tracking operational API."
        ),
    )

    @fastapi_app.exception_handler(CvHallucinationError)
    def _on_cv_hallucination(_request: Request, exc: CvHallucinationError) -> JSONResponse:
        payload = CvHallucinationErrorResponse(
            detail=str(exc),
            violations=[
                QaViolationView(code=v.code, field_path=v.field_path, message=v.message)
                for v in exc.violations
            ],
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=payload.model_dump(mode="json"),
        )

    @fastapi_app.get("/health", response_model=HealthLivenessResponse, tags=["health"])
    def health_liveness() -> HealthLivenessResponse:
        return HealthLivenessResponse()

    @fastapi_app.get("/health/scrapers", response_model=ScraperHealthResponse, tags=["health"])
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

    @fastapi_app.get("/api/tracks", response_model=TracksListResponse, tags=["tracks"])
    def api_list_tracks() -> TracksListResponse:
        return list_track_summaries(_bundle())

    @fastapi_app.get(
        "/api/tracks/{track_id}/scoring",
        response_model=TrackScoringConfigView,
        tags=["tracks"],
    )
    def api_get_track_scoring(track_id: str) -> TrackScoringConfigView:
        with _http_errors():
            return get_track_scoring_config(_bundle(), track_id=track_id)

    @fastapi_app.put(
        "/api/tracks/{track_id}/scoring",
        response_model=TrackScoringUpdateResponse,
        tags=["tracks"],
    )
    def api_update_track_scoring(
        track_id: str,
        payload: TrackScoringUpdateRequest,
    ) -> TrackScoringUpdateResponse:
        with _http_errors():
            return update_track_scoring_config(_bundle(), track_id=track_id, update=payload)

    @fastapi_app.get("/api/jobs", response_model=JobsListResponse, tags=["jobs"])
    def api_list_jobs(
        track_id: Annotated[str | None, Query()] = None,
        prefilter_only: Annotated[bool, Query()] = True,
        grade: Annotated[ScoreGrade | None, Query()] = None,
        application_status: Annotated[ApplicationStatus | None, Query()] = None,
        search: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> JobsListResponse:
        with _http_errors():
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

    @fastapi_app.get("/api/jobs/{job_id}", response_model=JobDetailResponse, tags=["jobs"])
    def api_get_job_detail(
        job_id: int,
        track_id: Annotated[str | None, Query()] = None,
    ) -> JobDetailResponse:
        with _http_errors():
            return get_job_detail(_bundle(), job_id=job_id, track_id=track_id)

    @fastapi_app.post(
        "/api/jobs/{job_id}/tracks/{track_id}/score",
        response_model=TrackMatchView,
        tags=["scoring"],
    )
    def api_score_job_for_track(job_id: int, track_id: str) -> TrackMatchView:
        bundle = _bundle()
        with _http_errors():
            return score_single_job_for_track(
                bundle, job_id=job_id, track_id=track_id, client=_client(bundle)
            )

    @fastapi_app.post("/api/scoring/run", response_model=BatchScoreResponse, tags=["scoring"])
    def api_run_batch_scoring(
        payload: Annotated[BatchScoreRequest | None, Body()] = None,
    ) -> BatchScoreResponse:
        bundle = _bundle()
        req = payload or BatchScoreRequest()
        with _http_errors():
            return run_batch_scoring(bundle, limit=req.limit, client=_client(bundle))

    @fastapi_app.post(
        "/api/jobs/{job_id}/tracks/{track_id}/prepare",
        response_model=PrepareCvResponse,
        responses={
            status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": CvHallucinationErrorResponse},
        },
        tags=["cv"],
    )
    def api_prepare_cv_for_job(job_id: int, track_id: str) -> PrepareCvResponse:
        bundle = _bundle()
        with _http_errors():
            return prepare_cv_for_job_and_track(
                bundle, job_id=job_id, track_id=track_id, pii=pii, client=_client(bundle)
            )

    @fastapi_app.get(
        "/api/jobs/{job_id}/tracks/{track_id}/cv.pdf",
        responses={
            status.HTTP_200_OK: {
                "content": {"application/pdf": {}},
                "description": "Offline Typst RenderCV PDF verified by qa_cv_gate.",
            }
        },
        tags=["cv"],
    )
    def api_download_cv_pdf(job_id: int, track_id: str) -> FileResponse:
        with _http_errors():
            pdf_path = get_verified_cv_pdf_path(_bundle(), job_id=job_id, track_id=track_id)
        return FileResponse(
            path=pdf_path,
            media_type="application/pdf",
            filename=f"cv_{track_id}_job_{job_id}.pdf",
        )

    @fastapi_app.get(
        "/api/applications", response_model=ApplicationsListResponse, tags=["applications"]
    )
    def api_list_applications(
        track_id: Annotated[str | None, Query()] = None,
        application_status: Annotated[ApplicationStatus | None, Query(alias="status")] = None,
    ) -> ApplicationsListResponse:
        with _http_errors():
            return list_applications(_bundle(), track_id=track_id, status=application_status)

    @fastapi_app.put(
        "/api/jobs/{job_id}/tracks/{track_id}/application",
        response_model=KanbanApplicationItem,
        tags=["applications"],
    )
    def api_upsert_application(
        job_id: int,
        track_id: str,
        payload: ApplicationUpdateRequest,
    ) -> KanbanApplicationItem:
        with _http_errors():
            return upsert_application_for_job(
                _bundle(), job_id=job_id, track_id=track_id, update=payload
            )

    @fastapi_app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa_or_static(full_path: str) -> FileResponse:
        normalized = full_path.lstrip("/")
        if _is_reserved_path(normalized):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
        index_html = dist_root / "index.html"
        if not index_html.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Frontend bundle not built"
            )
        if normalized:
            candidate = (dist_root / normalized).resolve()
            if not candidate.is_relative_to(dist_root):
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
            if candidate.is_file():
                return FileResponse(path=candidate)
        return FileResponse(path=index_html)

    return fastapi_app


app = create_app()
