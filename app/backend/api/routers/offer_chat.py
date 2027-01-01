"""Dedicated FastAPI router for per-offer AI chat threads and CV version history."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import FileResponse

from app.backend.ai.chat_schemas import (
    ChatQaViolation,
    ClearOfferChatResponse,
    CompiledCvHistoryItem,
    CompileOfferCvDraftRequest,
    OfferChatStateResponse,
    OfferCvHistoryResponse,
)
from app.backend.ai.chat_store import (
    clear_chat_messages,
    extract_latest_draft,
    get_cv_history_pdf_path,
    list_chat_messages,
    list_cv_history,
    load_offer_for_chat,
    save_cv_history_version,
    set_primary_cv_version,
)
from app.backend.ai.config import AiConfigurationError, AiExecutionError
from app.backend.ai.provider import build_opencode_session_id
from app.backend.api.schemas import CvHallucinationErrorResponse
from app.backend.cv_engine.qa_cv_gate import CvHallucinationError
from app.backend.cv_engine.rendercv_runner import (
    RenderCvExecutionError,
    RenderedCvArtifact,
    normalize_rendercv_locale,
    render_validated_cv_pdf,
)
from app.shared.config import PiiSettings, RuntimeBundle, load_pii_for_user
from app.shared.contracts import MasterFacts, TailoredCvDraft, TrackProfile

BundleLoader = Callable[[str], RuntimeBundle]
PiiLoader = Callable[[], PiiSettings | None]


class OfferCvCompiler(Protocol):
    def __call__(
        self,
        draft: TailoredCvDraft,
        *,
        master_facts: MasterFacts,
        track: TrackProfile,
        output_pdf_path: Path,
        target_language: Literal["es", "en"],
        allow_translation: bool,
    ) -> RenderedCvArtifact: ...


OfferChatStreamHandler = Callable[
    [Request, RuntimeBundle, int, str],
    Awaitable[Response],
]


@contextmanager
def _chat_http_errors() -> Iterator[None]:
    try:
        yield
    except CvHallucinationError:
        raise
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (AiConfigurationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except (AiExecutionError, RenderCvExecutionError) as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


def _history_url_prefix(user_id: str, job_id: int, track_id: str) -> str:
    return f"/api/users/{user_id}/jobs/{job_id}/tracks/{track_id}/cv-history"


def _resolve_scope(bundle: RuntimeBundle, *, job_id: int, track_id: str) -> TrackProfile:
    track = bundle.tracks.get(track_id)
    if track is None:
        msg = f"No se encontró el perfil '{track_id}'."
        raise KeyError(msg)
    load_offer_for_chat(bundle.env.jobhunter_db_path, job_id=job_id)
    return track


def _source_language_for_track(track: TrackProfile, default_locale: str) -> Literal["es", "en"]:
    resolved = normalize_rendercv_locale(track.cv_settings.locale or default_locale)
    return "en" if resolved == "english" else "es"


def _build_versioned_pdf_path(
    bundle: RuntimeBundle,
    *,
    job_id: int,
    track_id: str,
    language: Literal["es", "en"],
) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    base_dir = bundle.env.jobhunter_data_dir / "cvs" / bundle.user.user_id / track_id / "history"
    base_dir.mkdir(parents=True, exist_ok=True)
    return base_dir / f"cv_{track_id}_job_{job_id}_{language}_v{stamp}.pdf"


def build_offer_chat_router(
    bundle_loader: BundleLoader,
    *,
    pii_loader: PiiLoader | None = None,
    cv_compiler: OfferCvCompiler | None = None,
    stream_handler: OfferChatStreamHandler | None = None,
) -> APIRouter:
    """Create the per-offer AI chat and CV version history router."""
    router = APIRouter(tags=["chat"])

    @router.get(
        "/api/users/{user_id}/jobs/{job_id}/tracks/{track_id}/chat",
        response_model=OfferChatStateResponse,
    )
    def api_get_offer_chat_state(
        user_id: str,
        job_id: int,
        track_id: str,
    ) -> OfferChatStateResponse:
        with _chat_http_errors():
            bundle = bundle_loader(user_id)
            _resolve_scope(bundle, job_id=job_id, track_id=track_id)
            uid = bundle.user.user_id
            messages = list_chat_messages(
                bundle.env.jobhunter_db_path, user_id=uid, job_id=job_id, track_id=track_id
            )
            prefix = _history_url_prefix(uid, job_id, track_id)
            cv_history = list_cv_history(
                bundle.env.jobhunter_db_path,
                user_id=uid,
                job_id=job_id,
                track_id=track_id,
                url_prefix=prefix,
            )
            return OfferChatStateResponse(
                session_id=build_opencode_session_id(user_id=uid, scope=f"job-{job_id}-{track_id}"),
                user_id=uid,
                job_id=job_id,
                track_id=track_id,
                messages=messages,
                cv_history=cv_history,
                latest_draft=extract_latest_draft(messages),
            )

    @router.delete(
        "/api/users/{user_id}/jobs/{job_id}/tracks/{track_id}/chat",
        response_model=ClearOfferChatResponse,
    )
    def api_clear_offer_chat(
        user_id: str,
        job_id: int,
        track_id: str,
    ) -> ClearOfferChatResponse:
        with _chat_http_errors():
            bundle = bundle_loader(user_id)
            _resolve_scope(bundle, job_id=job_id, track_id=track_id)
            deleted = clear_chat_messages(
                bundle.env.jobhunter_db_path,
                user_id=bundle.user.user_id,
                job_id=job_id,
                track_id=track_id,
            )
            return ClearOfferChatResponse(deleted_messages=deleted)

    @router.post(
        "/api/users/{user_id}/jobs/{job_id}/tracks/{track_id}/chat/stream",
        responses={
            status.HTTP_200_OK: {
                "content": {"text/event-stream": {}},
                "description": "Vercel AI SDK v6 streaming response for per-offer chat.",
            }
        },
    )
    async def api_stream_offer_chat(
        request: Request,
        user_id: str,
        job_id: int,
        track_id: str,
    ) -> Response:
        with _chat_http_errors():
            bundle = bundle_loader(user_id)
            _resolve_scope(bundle, job_id=job_id, track_id=track_id)
            if stream_handler is None:
                raise HTTPException(
                    status_code=status.HTTP_501_NOT_IMPLEMENTED,
                    detail="El streaming de chat IA aún no está conectado en este entorno.",
                )
            return await stream_handler(request, bundle, job_id, track_id)

    @router.post(
        "/api/users/{user_id}/jobs/{job_id}/tracks/{track_id}/cv-compile",
        response_model=CompiledCvHistoryItem,
        responses={
            status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": CvHallucinationErrorResponse},
        },
    )
    def api_compile_offer_cv_draft(
        user_id: str,
        job_id: int,
        track_id: str,
        payload: CompileOfferCvDraftRequest,
    ) -> CompiledCvHistoryItem:
        with _chat_http_errors():
            bundle = bundle_loader(user_id)
            track = _resolve_scope(bundle, job_id=job_id, track_id=track_id)
            uid = bundle.user.user_id
            source_lang = _source_language_for_track(track, bundle.config.app.default_locale)
            allow_translation = payload.language != source_lang
            pdf_path = _build_versioned_pdf_path(
                bundle, job_id=job_id, track_id=track_id, language=payload.language
            )

            # Compilation runs strictly outside any SQLite transaction.
            if cv_compiler is not None:
                artifact = cv_compiler(
                    payload.draft,
                    master_facts=bundle.master_facts,
                    track=track,
                    output_pdf_path=pdf_path,
                    target_language=payload.language,
                    allow_translation=allow_translation,
                )
            else:
                injected_pii = pii_loader() if pii_loader is not None else None
                resolved_pii = (
                    injected_pii
                    if injected_pii is not None
                    else load_pii_for_user(uid, env=bundle.env)
                )
                artifact = render_validated_cv_pdf(
                    payload.draft,
                    master_facts=bundle.master_facts,
                    track=track,
                    output_pdf_path=pdf_path,
                    pii=resolved_pii,
                    default_locale=bundle.config.app.default_locale,
                    target_language=payload.language,
                    allow_translation=allow_translation,
                    strict_qa=False,
                )

            warnings = [
                ChatQaViolation(code=v.code, field_path=v.field_path, message=v.message)
                for v in artifact.qa_warnings
            ]
            return save_cv_history_version(
                bundle.env.jobhunter_db_path,
                user_id=uid,
                job_id=job_id,
                track_id=track_id,
                language=payload.language,
                pdf_path=artifact.pdf_path,
                draft=payload.draft,
                qa_warnings=warnings,
                url_prefix=_history_url_prefix(uid, job_id, track_id),
                set_primary=True,
            )

    @router.get(
        "/api/users/{user_id}/jobs/{job_id}/tracks/{track_id}/cv-history",
        response_model=OfferCvHistoryResponse,
    )
    def api_list_offer_cv_history(
        user_id: str,
        job_id: int,
        track_id: str,
    ) -> OfferCvHistoryResponse:
        with _chat_http_errors():
            bundle = bundle_loader(user_id)
            _resolve_scope(bundle, job_id=job_id, track_id=track_id)
            uid = bundle.user.user_id
            items = list_cv_history(
                bundle.env.jobhunter_db_path,
                user_id=uid,
                job_id=job_id,
                track_id=track_id,
                url_prefix=_history_url_prefix(uid, job_id, track_id),
            )
            return OfferCvHistoryResponse(items=items)

    @router.get(
        "/api/users/{user_id}/jobs/{job_id}/tracks/{track_id}/cv-history/{version_id}/pdf",
        responses={
            status.HTTP_200_OK: {
                "content": {"application/pdf": {}},
                "description": "Compiled CV version PDF stored in offer history.",
            }
        },
    )
    def api_download_offer_cv_version_pdf(
        user_id: str,
        job_id: int,
        track_id: str,
        version_id: int,
    ) -> FileResponse:
        with _chat_http_errors():
            bundle = bundle_loader(user_id)
            _resolve_scope(bundle, job_id=job_id, track_id=track_id)
            pdf_path = get_cv_history_pdf_path(
                bundle.env.jobhunter_db_path,
                user_id=bundle.user.user_id,
                job_id=job_id,
                track_id=track_id,
                version_id=version_id,
            )
            return FileResponse(path=pdf_path, media_type="application/pdf", filename=pdf_path.name)

    @router.post(
        "/api/users/{user_id}/jobs/{job_id}/tracks/{track_id}/cv-history/{version_id}/primary",
        response_model=CompiledCvHistoryItem,
    )
    def api_set_primary_offer_cv_version(
        user_id: str,
        job_id: int,
        track_id: str,
        version_id: int,
    ) -> CompiledCvHistoryItem:
        with _chat_http_errors():
            bundle = bundle_loader(user_id)
            _resolve_scope(bundle, job_id=job_id, track_id=track_id)
            uid = bundle.user.user_id
            return set_primary_cv_version(
                bundle.env.jobhunter_db_path,
                user_id=uid,
                job_id=job_id,
                track_id=track_id,
                version_id=version_id,
                url_prefix=_history_url_prefix(uid, job_id, track_id),
            )

    return router
