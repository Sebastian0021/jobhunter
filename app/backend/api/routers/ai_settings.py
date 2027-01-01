"""Dedicated FastAPI router for per-user BYOK AI settings and connectivity checks."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, status

from app.backend.ai.catalog import list_provider_models
from app.backend.ai.config import (
    AiConfigurationError,
    AiConnectionTestRequest,
    AiConnectionTestResult,
    AiExecutionError,
    AiModelsListResponse,
    AiSettingsPublicView,
    AiSettingsUpdateRequest,
    UserAiSettings,
    apply_ai_settings_update,
    apply_connection_test_overrides,
    load_user_ai_settings,
    resolve_effective_base_url,
    sanitize_error_message,
    save_user_ai_settings,
    to_public_ai_settings_view,
)
from app.backend.ai.resolver import run_ai_connection_test
from app.shared.config import RuntimeBundle

BundleLoader = Callable[[str], RuntimeBundle]
ConnectionTester = Callable[[UserAiSettings, str], AiConnectionTestResult]
ModelsFetcher = Callable[[UserAiSettings], AiModelsListResponse]


@contextmanager
def _ai_http_errors() -> Iterator[None]:
    try:
        yield
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (AiConfigurationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except AiExecutionError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


def build_ai_settings_router(
    bundle_loader: BundleLoader,
    *,
    connection_tester: ConnectionTester | None = None,
    models_fetcher: ModelsFetcher | None = None,
) -> APIRouter:
    """Create the /api/users/{user_id}/ai-settings router without importing main.py."""
    router = APIRouter(tags=["ai"])

    def _run_test(settings: UserAiSettings, user_id: str) -> AiConnectionTestResult:
        if connection_tester is not None:
            return connection_tester(settings, user_id)
        return run_ai_connection_test(settings, user_id=user_id)

    def _fetch_models(settings: UserAiSettings) -> AiModelsListResponse:
        if models_fetcher is not None:
            return models_fetcher(settings)
        return list_provider_models(settings)

    @router.get(
        "/api/users/{user_id}/ai-settings",
        response_model=AiSettingsPublicView,
    )
    def api_get_user_ai_settings(user_id: str) -> AiSettingsPublicView:
        with _ai_http_errors():
            bundle = bundle_loader(user_id)
            settings = load_user_ai_settings(bundle.env, bundle.user.user_id)
            return to_public_ai_settings_view(settings, env=bundle.env)

    @router.put(
        "/api/users/{user_id}/ai-settings",
        response_model=AiSettingsPublicView,
    )
    def api_update_user_ai_settings(
        user_id: str,
        payload: AiSettingsUpdateRequest,
    ) -> AiSettingsPublicView:
        with _ai_http_errors():
            bundle = bundle_loader(user_id)
            existing = load_user_ai_settings(bundle.env, bundle.user.user_id)
            updated = apply_ai_settings_update(existing, payload)
            save_user_ai_settings(bundle.env, bundle.user.user_id, updated)
            return to_public_ai_settings_view(updated, env=bundle.env)

    @router.post(
        "/api/users/{user_id}/ai-settings/test",
        response_model=AiConnectionTestResult,
    )
    def api_test_user_ai_connection(
        user_id: str,
        payload: Annotated[AiConnectionTestRequest | None, Body()] = None,
    ) -> AiConnectionTestResult:
        with _ai_http_errors():
            bundle = bundle_loader(user_id)
            existing = load_user_ai_settings(bundle.env, bundle.user.user_id)
            candidate = (
                apply_connection_test_overrides(existing, payload)
                if payload is not None
                else existing
            )
            try:
                result = _run_test(candidate, bundle.user.user_id)
            except Exception as exc:
                safe_detail = sanitize_error_message(str(exc), candidate.api_key)
                return AiConnectionTestResult(
                    ok=False,
                    provider=candidate.provider,
                    model_used=candidate.default_model,
                    effective_base_url=resolve_effective_base_url(candidate),
                    latency_ms=0,
                    error_detail=safe_detail,
                )

            if result.error_detail:
                return result.model_copy(
                    update={
                        "error_detail": sanitize_error_message(
                            result.error_detail,
                            candidate.api_key,
                        )
                    }
                )
            return result

    @router.post(
        "/api/users/{user_id}/ai-settings/models",
        response_model=AiModelsListResponse,
    )
    def api_list_user_ai_models(
        user_id: str,
        payload: Annotated[AiConnectionTestRequest | None, Body()] = None,
    ) -> AiModelsListResponse:
        with _ai_http_errors():
            bundle = bundle_loader(user_id)
            existing = load_user_ai_settings(bundle.env, bundle.user.user_id)
            candidate = (
                apply_connection_test_overrides(existing, payload)
                if payload is not None
                else existing
            )
            result = _fetch_models(candidate)
            if result.warning:
                return result.model_copy(
                    update={"warning": sanitize_error_message(result.warning, candidate.api_key)}
                )
            return result

    return router
