"""FastAPI application factory and routes for job-hunter."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Body, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from app.backend.ai.config import (
    AiConnectionTestResult,
    AiExecutionError,
    AiModelsListResponse,
    UserAiSettings,
)
from app.backend.ai.resolver import LlmClientProtocol, resolve_llm_client
from app.backend.api.ingest_runner import IngestAlreadyRunningError, IngestJobManager
from app.backend.api.routers.ai_settings import build_ai_settings_router
from app.backend.api.routers.offer_chat import (
    OfferChatStreamHandler,
    OfferCvCompiler,
    build_offer_chat_router,
)
from app.backend.api.schemas import (
    ApplicationsListResponse,
    ApplicationUpdateRequest,
    BatchScoreRequest,
    BatchScoreResponse,
    CleanupRequest,
    CleanupResponse,
    CvHallucinationErrorResponse,
    EnrichJobResponse,
    HealthLivenessResponse,
    IngestRunRequest,
    IngestRunStatusView,
    JobDetailResponse,
    JobsListResponse,
    KanbanApplicationItem,
    ManualOfferRequest,
    MasterFactsUpdateRequest,
    PrepareCvOptionsRequest,
    PrepareCvRequest,
    PrepareCvResponse,
    QaViolationView,
    RejectJobRequest,
    RejectJobResponse,
    ScraperHealthResponse,
    TrackMatchView,
    TrackScoringConfigView,
    TrackScoringUpdateRequest,
    TrackScoringUpdateResponse,
    TracksListResponse,
    UpdateApplyRequest,
    UpdateCheckView,
    UpdateStatusView,
    UsersListResponse,
    UserSummary,
    UserUpdateRequest,
)
from app.backend.api.service import (
    create_manual_offer_for_user,
    enrich_job_for_user,
    generate_track_cv_preview_pdf,
    get_job_detail,
    get_scraper_health,
    get_track_scoring_config,
    get_user_contact,
    get_user_master_facts,
    get_verified_cv_pdf_path,
    list_applications,
    list_jobs,
    list_track_summaries,
    list_users,
    prepare_cv_for_job_and_track,
    reject_job_for_user,
    run_batch_scoring,
    run_cleanup_for_user,
    score_single_job_for_track,
    update_track_scoring_config,
    update_user_contact,
    update_user_master_facts,
    update_user_profile,
    upsert_application_for_job,
)
from app.backend.api.update_manager import (
    UpdateBlockedError,
    UpdateConflictError,
    UpdateMajorRequiredError,
    check_for_updates,
    get_update_status,
    start_update_job,
)
from app.backend.cv_engine.qa_cv_gate import CvHallucinationError
from app.backend.cv_engine.rendercv_runner import RenderCvExecutionError
from app.backend.ingestors import IngestorRegistry
from app.backend.llm.hermes_client import HermesExecutionError, LlmPolicyError
from app.hermes.profiles import PiiViolationError
from app.shared.config import (
    EnvSettings,
    PiiSettings,
    RuntimeBundle,
    load_runtime_bundle,
    load_user_bundle,
)
from app.shared.contracts import ApplicationStatus, MasterFacts, ScoreGrade, UserContactProfile
from app.shared.update_verify import get_project_version

DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
_RESERVED_PREFIXES = ("api", "health")


@contextmanager
def _http_errors() -> Iterator[None]:
    """Translate domain exceptions from the service layer into HTTP errors."""
    try:
        yield
    except CvHallucinationError:
        raise
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except UpdateMajorRequiredError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (PiiViolationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except (
        LlmPolicyError,
        IngestAlreadyRunningError,
        UpdateConflictError,
        UpdateBlockedError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (HermesExecutionError, AiExecutionError, RenderCvExecutionError) as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


def _is_reserved_path(path: str) -> bool:
    head = path.split("/", 1)[0]
    return head in _RESERVED_PREFIXES


def _user_api_prefix(user_id: str | None) -> str:
    return f"/api/users/{user_id}" if user_id is not None else "/api"


def create_app(
    env: EnvSettings | None = None,
    *,
    pii: PiiSettings | None = None,
    client_factory: Callable[[RuntimeBundle], LlmClientProtocol] | None = None,
    ai_connection_tester: Callable[[UserAiSettings, str], AiConnectionTestResult] | None = None,
    ai_models_fetcher: Callable[[UserAiSettings], AiModelsListResponse] | None = None,
    offer_chat_stream_handler: OfferChatStreamHandler | None = None,
    offer_cv_compiler: OfferCvCompiler | None = None,
    ingest_manager: IngestJobManager | None = None,
    ingestor_registry: IngestorRegistry | None = None,
    frontend_dist_dir: Path | None = None,
    repo_root: Path | None = None,
) -> FastAPI:
    """Create a FastAPI instance dynamically loading 0..N users and tracks without PII leakage."""
    resolved_repo_root = (repo_root or DEFAULT_REPO_ROOT).resolve()
    dist_root = (frontend_dist_dir or DEFAULT_FRONTEND_DIST).resolve()
    runner = ingest_manager or IngestJobManager(registry=ingestor_registry)

    def _installed_version() -> str:
        pyproject = resolved_repo_root / "pyproject.toml"
        return get_project_version(pyproject if pyproject.is_file() else None)

    def _env() -> EnvSettings:
        return env if env is not None else EnvSettings()

    def _bundle(user_id: str | None = None) -> RuntimeBundle:
        # Reloaded per request so users/tracks created by Hermes appear without restarting.
        if user_id is not None:
            return load_user_bundle(_env(), user_id=user_id)
        return load_runtime_bundle(_env())

    def _client(bundle: RuntimeBundle) -> LlmClientProtocol:
        if client_factory is not None:
            return client_factory(bundle)
        return resolve_llm_client(bundle)

    def _pdf_response(
        bundle: RuntimeBundle,
        job_id: int,
        track_id: str,
        *,
        lang: Literal["es", "en"] | None = None,
    ) -> FileResponse:
        pdf_path = get_verified_cv_pdf_path(bundle, job_id=job_id, track_id=track_id, lang=lang)
        suffix = f"_{lang}" if lang else ""
        return FileResponse(
            path=pdf_path,
            media_type="application/pdf",
            filename=f"cv_{track_id}_job_{job_id}{suffix}.pdf",
        )

    fastapi_app = FastAPI(
        title="job-hunter API",
        version=get_project_version(),
        description=(
            "Self-hosted human-in-the-loop multi-user and multi-profile job search, "
            "anti-hallucination CV tailoring, live SSE ingestion, and application tracking API."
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

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------

    @fastapi_app.get("/health", response_model=HealthLivenessResponse, tags=["health"])
    def health_liveness() -> HealthLivenessResponse:
        return HealthLivenessResponse(version=_installed_version())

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

    # ------------------------------------------------------------------
    # System Updates (/api/system/updates/*)
    # ------------------------------------------------------------------

    @fastapi_app.get(
        "/api/system/updates/check",
        response_model=UpdateCheckView,
        tags=["system"],
    )
    def api_check_system_updates() -> UpdateCheckView:
        with _http_errors():
            return check_for_updates(resolved_repo_root, _env())

    @fastapi_app.post(
        "/api/system/updates/apply",
        response_model=UpdateStatusView,
        status_code=status.HTTP_202_ACCEPTED,
        tags=["system"],
    )
    def api_apply_system_update(
        payload: Annotated[UpdateApplyRequest | None, Body()] = None,
    ) -> UpdateStatusView:
        req = payload or UpdateApplyRequest()
        with _http_errors():
            return start_update_job(
                resolved_repo_root,
                _env(),
                allow_major=req.allow_major,
            )

    @fastapi_app.get(
        "/api/system/updates/status",
        response_model=UpdateStatusView,
        tags=["system"],
    )
    def api_get_system_update_status() -> UpdateStatusView:
        with _http_errors():
            return get_update_status(_env(), current_version=_installed_version())

    # ------------------------------------------------------------------
    # Multi-User Operational API (/api/users/...)
    # ------------------------------------------------------------------

    @fastapi_app.get("/api/users", response_model=UsersListResponse, tags=["users"])
    def api_list_users() -> UsersListResponse:
        return list_users(_env())

    @fastapi_app.put("/api/users/{user_id}", response_model=UserSummary, tags=["users"])
    def api_update_user(user_id: str, payload: UserUpdateRequest) -> UserSummary:
        with _http_errors():
            return update_user_profile(_env(), user_id=user_id, update=payload)

    @fastapi_app.get(
        "/api/users/{user_id}/master-facts",
        response_model=MasterFacts,
        tags=["users", "career"],
    )
    def api_get_user_master_facts(user_id: str) -> MasterFacts:
        with _http_errors():
            return get_user_master_facts(_bundle(user_id))

    @fastapi_app.put(
        "/api/users/{user_id}/master-facts",
        response_model=MasterFacts,
        tags=["users", "career"],
    )
    def api_update_user_master_facts(
        user_id: str,
        payload: MasterFactsUpdateRequest,
    ) -> MasterFacts:
        with _http_errors():
            return update_user_master_facts(_bundle(user_id), update=payload)

    @fastapi_app.get(
        "/api/users/{user_id}/contact",
        response_model=UserContactProfile,
        tags=["users", "contact"],
    )
    def api_get_user_contact(user_id: str) -> UserContactProfile:
        with _http_errors():
            return get_user_contact(_bundle(user_id))

    @fastapi_app.put(
        "/api/users/{user_id}/contact",
        response_model=UserContactProfile,
        tags=["users", "contact"],
    )
    def api_update_user_contact(
        user_id: str,
        payload: UserContactProfile,
    ) -> UserContactProfile:
        with _http_errors():
            return update_user_contact(_bundle(user_id), contact=payload)

    @fastapi_app.get(
        "/api/users/{user_id}/tracks",
        response_model=TracksListResponse,
        tags=["users", "tracks"],
    )
    def api_list_user_tracks(user_id: str) -> TracksListResponse:
        with _http_errors():
            return list_track_summaries(_bundle(user_id))

    @fastapi_app.get(
        "/api/users/{user_id}/tracks/{track_id}/cv-preview.pdf",
        responses={
            status.HTTP_200_OK: {
                "content": {"application/pdf": {}},
                "description": "Zero-cost offline RenderCV template preview PDF (no AI).",
            }
        },
        tags=["users", "tracks", "cv"],
    )
    def api_download_user_track_cv_preview(
        user_id: str,
        track_id: str,
        lang: Annotated[Literal["es", "en"] | None, Query()] = None,
    ) -> FileResponse:
        with _http_errors():
            pdf_path, resolved_lang = generate_track_cv_preview_pdf(
                _bundle(user_id),
                track_id=track_id,
                language=lang,
            )
            return FileResponse(
                path=pdf_path,
                media_type="application/pdf",
                filename=f"cv_preview_{track_id}_{resolved_lang}.pdf",
            )

    @fastapi_app.get(
        "/api/users/{user_id}/tracks/{track_id}/scoring",
        response_model=TrackScoringConfigView,
        tags=["users", "tracks"],
    )
    def api_get_user_track_scoring(user_id: str, track_id: str) -> TrackScoringConfigView:
        with _http_errors():
            return get_track_scoring_config(_bundle(user_id), track_id=track_id)

    @fastapi_app.put(
        "/api/users/{user_id}/tracks/{track_id}/scoring",
        response_model=TrackScoringUpdateResponse,
        tags=["users", "tracks"],
    )
    def api_update_user_track_scoring(
        user_id: str,
        track_id: str,
        payload: TrackScoringUpdateRequest,
    ) -> TrackScoringUpdateResponse:
        with _http_errors():
            return update_track_scoring_config(_bundle(user_id), track_id=track_id, update=payload)

    @fastapi_app.get(
        "/api/users/{user_id}/jobs",
        response_model=JobsListResponse,
        tags=["users", "jobs"],
    )
    def api_list_user_jobs(
        user_id: str,
        track_id: Annotated[str | None, Query()] = None,
        prefilter_only: Annotated[bool, Query()] = True,
        grade: Annotated[ScoreGrade | None, Query()] = None,
        application_status: Annotated[ApplicationStatus | None, Query()] = None,
        exclude_applied: Annotated[bool, Query()] = False,
        source_id: Annotated[str | None, Query()] = None,
        max_age_days: Annotated[int | None, Query(ge=1, le=365)] = None,
        min_lexical_score: Annotated[float | None, Query(ge=0.0, le=100.0)] = None,
        search: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> JobsListResponse:
        with _http_errors():
            return list_jobs(
                _bundle(user_id),
                track_id=track_id,
                prefilter_only=prefilter_only,
                grade=grade,
                application_status=application_status,
                exclude_applied=exclude_applied,
                source_id=source_id,
                max_age_days=max_age_days,
                min_lexical_score=min_lexical_score,
                search=search,
                limit=limit,
                offset=offset,
                url_prefix=_user_api_prefix(user_id),
                scope_to_user=True,
            )

    @fastapi_app.post(
        "/api/users/{user_id}/jobs/manual",
        response_model=JobDetailResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["users", "jobs"],
    )
    def api_create_user_manual_offer(
        user_id: str,
        payload: ManualOfferRequest,
    ) -> JobDetailResponse:
        with _http_errors():
            return create_manual_offer_for_user(
                _bundle(user_id),
                request=payload,
                url_prefix=_user_api_prefix(user_id),
            )

    @fastapi_app.get(
        "/api/users/{user_id}/jobs/{job_id}",
        response_model=JobDetailResponse,
        tags=["users", "jobs"],
    )
    def api_get_user_job_detail(
        user_id: str,
        job_id: int,
        track_id: Annotated[str | None, Query()] = None,
    ) -> JobDetailResponse:
        with _http_errors():
            return get_job_detail(
                _bundle(user_id),
                job_id=job_id,
                track_id=track_id,
                url_prefix=_user_api_prefix(user_id),
            )

    @fastapi_app.post(
        "/api/users/{user_id}/jobs/{job_id}/enrich",
        response_model=EnrichJobResponse,
        tags=["users", "jobs"],
    )
    def api_enrich_user_job(
        user_id: str,
        job_id: int,
        track_id: Annotated[str | None, Query()] = None,
    ) -> EnrichJobResponse:
        with _http_errors():
            return enrich_job_for_user(
                _bundle(user_id),
                job_id=job_id,
                track_id=track_id,
                registry=ingestor_registry,
                url_prefix=_user_api_prefix(user_id),
            )

    @fastapi_app.post(
        "/api/users/{user_id}/jobs/{job_id}/prepare-cv",
        response_model=PrepareCvResponse,
        responses={
            status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": CvHallucinationErrorResponse},
        },
        tags=["users", "cv"],
    )
    def api_prepare_user_job_cv_bilingual(
        user_id: str,
        job_id: int,
        payload: PrepareCvRequest,
    ) -> PrepareCvResponse:
        with _http_errors():
            bundle = _bundle(user_id)
            return prepare_cv_for_job_and_track(
                bundle,
                job_id=job_id,
                track_id=payload.track_id,
                language=payload.language,
                pii=pii,
                client=_client(bundle),
                registry=ingestor_registry,
                url_prefix=_user_api_prefix(user_id),
            )

    @fastapi_app.get(
        "/api/users/{user_id}/jobs/{job_id}/cv.pdf",
        responses={
            status.HTTP_200_OK: {
                "content": {"application/pdf": {}},
                "description": "Offline Typst RenderCV PDF verified by qa_cv_gate.",
            }
        },
        tags=["users", "cv"],
    )
    def api_download_user_job_cv_pdf(
        user_id: str,
        job_id: int,
        track_id: Annotated[str, Query()],
        lang: Annotated[Literal["es", "en"] | None, Query()] = None,
    ) -> FileResponse:
        with _http_errors():
            return _pdf_response(_bundle(user_id), job_id, track_id, lang=lang)

    @fastapi_app.post(
        "/api/users/{user_id}/jobs/{job_id}/reject",
        response_model=RejectJobResponse,
        tags=["users", "jobs"],
    )
    def api_reject_user_job(
        user_id: str,
        job_id: int,
        payload: Annotated[RejectJobRequest | None, Body()] = None,
    ) -> RejectJobResponse:
        req = payload or RejectJobRequest()
        with _http_errors():
            return reject_job_for_user(_bundle(user_id), job_id=job_id, track_id=req.track_id)

    @fastapi_app.post(
        "/api/users/{user_id}/cleanup",
        response_model=CleanupResponse,
        tags=["users", "lifecycle"],
    )
    def api_cleanup_user_jobs(
        user_id: str,
        payload: Annotated[CleanupRequest | None, Body()] = None,
    ) -> CleanupResponse:
        with _http_errors():
            return run_cleanup_for_user(_bundle(user_id), request=payload)

    @fastapi_app.post(
        "/api/users/{user_id}/ingest/run",
        response_model=IngestRunStatusView,
        status_code=status.HTTP_202_ACCEPTED,
        tags=["users", "ingest"],
    )
    def api_start_user_ingest(
        user_id: str,
        payload: Annotated[IngestRunRequest | None, Body()] = None,
    ) -> IngestRunStatusView:
        req = payload or IngestRunRequest()
        with _http_errors():
            bundle = _bundle(user_id)
            return runner.start_run(
                bundle,
                track_id=req.track_id,
                track_ids=req.track_ids,
                ingestor_ids=req.ingestor_ids,
                clean_before=req.clean_before,
                recalculate_after=req.recalculate_after,
            )

    @fastapi_app.get(
        "/api/users/{user_id}/ingest/status",
        response_model=IngestRunStatusView,
        tags=["users", "ingest"],
    )
    def api_get_user_ingest_status(user_id: str) -> IngestRunStatusView:
        with _http_errors():
            bundle = _bundle(user_id)
            return runner.get_status(bundle.user.user_id)

    @fastapi_app.get(
        "/api/users/{user_id}/ingest/stream",
        responses={
            status.HTTP_200_OK: {
                "content": {"text/event-stream": {}},
                "description": "Server-Sent Events stream of live ingestion progress.",
            }
        },
        tags=["users", "ingest"],
    )
    def api_stream_user_ingest(user_id: str) -> StreamingResponse:
        with _http_errors():
            bundle = _bundle(user_id)
        return StreamingResponse(
            runner.stream_events(bundle.user.user_id),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @fastapi_app.get(
        "/api/users/{user_id}/applications",
        response_model=ApplicationsListResponse,
        tags=["users", "applications"],
    )
    def api_list_user_applications(
        user_id: str,
        track_id: Annotated[str | None, Query()] = None,
        application_status: Annotated[ApplicationStatus | None, Query(alias="status")] = None,
    ) -> ApplicationsListResponse:
        with _http_errors():
            return list_applications(
                _bundle(user_id),
                track_id=track_id,
                status=application_status,
                url_prefix=_user_api_prefix(user_id),
            )

    @fastapi_app.put(
        "/api/users/{user_id}/jobs/{job_id}/tracks/{track_id}/application",
        response_model=KanbanApplicationItem,
        tags=["users", "applications"],
    )
    def api_upsert_user_application(
        user_id: str,
        job_id: int,
        track_id: str,
        payload: ApplicationUpdateRequest,
    ) -> KanbanApplicationItem:
        with _http_errors():
            return upsert_application_for_job(
                _bundle(user_id),
                job_id=job_id,
                track_id=track_id,
                update=payload,
                url_prefix=_user_api_prefix(user_id),
            )

    @fastapi_app.post(
        "/api/users/{user_id}/jobs/{job_id}/tracks/{track_id}/score",
        response_model=TrackMatchView,
        tags=["users", "scoring"],
    )
    def api_score_user_job_for_track(
        user_id: str,
        job_id: int,
        track_id: str,
    ) -> TrackMatchView:
        with _http_errors():
            bundle = _bundle(user_id)
            return score_single_job_for_track(
                bundle, job_id=job_id, track_id=track_id, client=_client(bundle)
            )

    @fastapi_app.post(
        "/api/users/{user_id}/jobs/{job_id}/tracks/{track_id}/prepare",
        response_model=PrepareCvResponse,
        responses={
            status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": CvHallucinationErrorResponse},
        },
        tags=["users", "cv"],
    )
    def api_prepare_user_cv_for_job(
        user_id: str,
        job_id: int,
        track_id: str,
        payload: Annotated[PrepareCvOptionsRequest | None, Body()] = None,
    ) -> PrepareCvResponse:
        with _http_errors():
            bundle = _bundle(user_id)
            return prepare_cv_for_job_and_track(
                bundle,
                job_id=job_id,
                track_id=track_id,
                language=payload.language if payload is not None else None,
                pii=pii,
                client=_client(bundle),
                registry=ingestor_registry,
                url_prefix=_user_api_prefix(user_id),
            )

    @fastapi_app.get(
        "/api/users/{user_id}/jobs/{job_id}/tracks/{track_id}/cv.pdf",
        responses={
            status.HTTP_200_OK: {
                "content": {"application/pdf": {}},
                "description": "Offline Typst RenderCV PDF verified by qa_cv_gate.",
            }
        },
        tags=["users", "cv"],
    )
    def api_download_user_cv_pdf(
        user_id: str,
        job_id: int,
        track_id: str,
        lang: Annotated[Literal["es", "en"] | None, Query()] = None,
    ) -> FileResponse:
        with _http_errors():
            return _pdf_response(_bundle(user_id), job_id, track_id, lang=lang)

    # ------------------------------------------------------------------
    # Legacy Default-User Aliases (/api/...)
    # ------------------------------------------------------------------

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
        exclude_applied: Annotated[bool, Query()] = False,
        source_id: Annotated[str | None, Query()] = None,
        max_age_days: Annotated[int | None, Query(ge=1, le=365)] = None,
        min_lexical_score: Annotated[float | None, Query(ge=0.0, le=100.0)] = None,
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
                exclude_applied=exclude_applied,
                source_id=source_id,
                max_age_days=max_age_days,
                min_lexical_score=min_lexical_score,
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
    def api_prepare_cv_for_job(
        job_id: int,
        track_id: str,
        payload: Annotated[PrepareCvOptionsRequest | None, Body()] = None,
    ) -> PrepareCvResponse:
        bundle = _bundle()
        with _http_errors():
            return prepare_cv_for_job_and_track(
                bundle,
                job_id=job_id,
                track_id=track_id,
                language=payload.language if payload is not None else None,
                pii=pii,
                client=_client(bundle),
                registry=ingestor_registry,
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
    def api_download_cv_pdf(
        job_id: int,
        track_id: str,
        lang: Annotated[Literal["es", "en"] | None, Query()] = None,
    ) -> FileResponse:
        with _http_errors():
            return _pdf_response(_bundle(), job_id, track_id, lang=lang)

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

    fastapi_app.include_router(
        build_ai_settings_router(
            lambda uid: _bundle(uid),
            connection_tester=ai_connection_tester,
            models_fetcher=ai_models_fetcher,
        )
    )
    fastapi_app.include_router(
        build_offer_chat_router(
            lambda uid: _bundle(uid),
            pii_loader=lambda: pii,
            cv_compiler=offer_cv_compiler,
            stream_handler=offer_chat_stream_handler,
        )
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
