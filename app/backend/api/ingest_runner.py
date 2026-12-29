"""Live per-user ingestion runner with concurrency lock and SSE event streaming."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from app.backend.api.schemas import IngestProgressEventView, IngestRunStatusView
from app.backend.ingestors import BaseIngestor, IngestorRegistry
from app.backend.pipeline import PipelineProgressEvent, run_ingestion_pipeline
from app.shared.config import RuntimeBundle

_VALID_STAGES = frozenset(
    {"cleaning", "scraping", "ingestor_done", "recalculating", "done", "error", "idle"}
)


class IngestAlreadyRunningError(RuntimeError):
    """Raised when an ingestion run is already active for a user."""

    def __init__(self, user_id: str, run_id: str) -> None:
        self.user_id = user_id
        self.run_id = run_id
        super().__init__(f"Ingestion already running for user {user_id!r} (run_id={run_id})")


def _format_sse(event: IngestProgressEventView) -> str:
    return f"event: {event.stage}\ndata: {event.model_dump_json()}\n\n"


@dataclass
class _UserIngestRun:
    run_id: str
    user_id: str
    status: Literal["idle", "running", "completed", "error"]
    started_at: datetime
    track_id: str | None = None
    track_ids: list[str] | None = None
    ingestor_ids: list[str] | None = None
    finished_at: datetime | None = None
    error_message: str | None = None
    events: list[IngestProgressEventView] = field(default_factory=list)
    condition: threading.Condition = field(default_factory=threading.Condition)

    def append_event(self, event: IngestProgressEventView) -> None:
        with self.condition:
            self.events.append(event)
            self.condition.notify_all()

    def finish(
        self,
        *,
        status: Literal["completed", "error"],
        error_message: str | None = None,
    ) -> None:
        with self.condition:
            self.status = status
            self.finished_at = datetime.now(UTC)
            self.error_message = error_message
            if status == "error" and (not self.events or self.events[-1].stage != "error"):
                last = self.events[-1] if self.events else None
                self.events.append(
                    IngestProgressEventView(
                        stage="error",
                        message=error_message or "Ingestion failed.",
                        current=last.current if last else 0,
                        total=last.total if last else 0,
                        metrics={},
                        timestamp=self.finished_at,
                    )
                )
            self.condition.notify_all()

    def to_status_view(self) -> IngestRunStatusView:
        with self.condition:
            last_event = self.events[-1] if self.events else None
            return IngestRunStatusView(
                run_id=self.run_id,
                user_id=self.user_id,
                status=self.status,
                started_at=self.started_at,
                finished_at=self.finished_at,
                track_id=self.track_id,
                track_ids=list(self.track_ids) if self.track_ids is not None else None,
                ingestor_ids=list(self.ingestor_ids) if self.ingestor_ids is not None else None,
                current=last_event.current if last_event else 0,
                total=last_event.total if last_event else 0,
                last_event=last_event,
                events_count=len(self.events),
                error_message=self.error_message,
            )


class IngestJobManager:
    """Manages per-user background ingestion runs with an anti-concurrency lock and SSE stream."""

    def __init__(
        self,
        *,
        registry: IngestorRegistry | None = None,
        ingestors_factory: Callable[[RuntimeBundle], list[BaseIngestor]] | None = None,
        heartbeat_seconds: float = 15.0,
    ) -> None:
        self._registry = registry
        self._ingestors_factory = ingestors_factory
        self._heartbeat_seconds = heartbeat_seconds
        self._lock = threading.Lock()
        self._runs: dict[str, _UserIngestRun] = {}

    def start_run(
        self,
        bundle: RuntimeBundle,
        *,
        track_id: str | None = None,
        track_ids: list[str] | None = None,
        ingestor_ids: list[str] | None = None,
        clean_before: bool = True,
        recalculate_after: bool = True,
    ) -> IngestRunStatusView:
        cleaned_track_ids: list[str] | None = None
        if track_ids is not None:
            cleaned_track_ids = list(
                dict.fromkeys(item.strip() for item in track_ids if item.strip())
            )
            if not cleaned_track_ids:
                msg = "track_ids cannot be empty"
                raise ValueError(msg)
            for tid in cleaned_track_ids:
                if tid not in bundle.tracks:
                    msg = f"Unknown track_id {tid!r}"
                    raise KeyError(msg)
        if track_id is not None and track_id not in bundle.tracks:
            msg = f"Unknown track_id {track_id!r}"
            raise KeyError(msg)
        if (
            track_id is not None
            and cleaned_track_ids is not None
            and track_id not in cleaned_track_ids
        ):
            cleaned_track_ids.append(track_id)

        cleaned_ingestors = (
            [item.strip() for item in ingestor_ids if item.strip()]
            if ingestor_ids is not None
            else None
        )
        user_id = bundle.user.user_id

        with self._lock:
            existing = self._runs.get(user_id)
            if existing is not None and existing.status == "running":
                raise IngestAlreadyRunningError(user_id, existing.run_id)
            run = _UserIngestRun(
                run_id=uuid.uuid4().hex[:12],
                user_id=user_id,
                status="running",
                started_at=datetime.now(UTC),
                track_id=track_id,
                track_ids=cleaned_track_ids,
                ingestor_ids=cleaned_ingestors,
            )
            self._runs[user_id] = run

        def _on_event(evt: PipelineProgressEvent) -> None:
            stage = evt.stage if evt.stage in _VALID_STAGES else "scraping"
            view = IngestProgressEventView(
                stage=stage,  # type: ignore[arg-type]
                message=evt.message,
                ingestor_id=evt.ingestor_id,
                current=max(0, evt.current),
                total=max(0, evt.total),
                metrics=dict(evt.metrics),
                timestamp=datetime.now(UTC),
            )
            run.append_event(view)

        def _worker() -> None:
            try:
                custom_ingestors = (
                    self._ingestors_factory(bundle) if self._ingestors_factory is not None else None
                )
                run_ingestion_pipeline(
                    bundle,
                    dry_run=False,
                    ingestors=custom_ingestors,
                    registry=self._registry,
                    only_ingestors=cleaned_ingestors,
                    track_id=track_id,
                    track_ids=cleaned_track_ids,
                    clean_before=clean_before,
                    recalculate_after=recalculate_after,
                    on_event=_on_event,
                )
            except Exception as exc:  # noqa: BLE001
                run.finish(status="error", error_message=f"{type(exc).__name__}: {exc}")
            else:
                run.finish(status="completed")

        worker = threading.Thread(
            target=_worker,
            name=f"ingest-{user_id}-{run.run_id}",
            daemon=True,
        )
        worker.start()
        return run.to_status_view()

    def get_status(self, user_id: str) -> IngestRunStatusView:
        with self._lock:
            run = self._runs.get(user_id)
        if run is None:
            return IngestRunStatusView(user_id=user_id, status="idle")
        return run.to_status_view()

    def stream_events(self, user_id: str) -> Iterator[str]:
        with self._lock:
            run = self._runs.get(user_id)
        if run is None:
            idle_event = IngestProgressEventView(
                stage="idle",
                message="No hay ninguna búsqueda en curso.",
                timestamp=datetime.now(UTC),
            )
            yield _format_sse(idle_event)
            return

        cursor = 0
        while True:
            with run.condition:
                while cursor >= len(run.events) and run.status == "running":
                    notified = run.condition.wait(timeout=self._heartbeat_seconds)
                    if not notified and cursor >= len(run.events) and run.status == "running":
                        break
                batch = run.events[cursor:]
                cursor += len(batch)
                done = run.status != "running" and cursor >= len(run.events)

            if batch:
                for event in batch:
                    yield _format_sse(event)
            elif not done:
                yield ": keep-alive\n\n"

            if done:
                break
