"""Offline TDD tests for HTTP 429/503 backoff, Retry-After, and LinkedIn degradation tracing."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

from app.backend.ingestors.html_common import (
    HtmlFetchResult,
    fetch_html_content,
    fetch_html_with_status,
)
from app.backend.ingestors.linkedin_ingestor import LinkedInGuestIngestor
from app.backend.pipeline import PipelineProgressEvent, run_ingestion_pipeline
from app.shared.config import EnvSettings, RuntimeBundle
from app.shared.contracts import (
    AppYamlConfig,
    HermesConfig,
    IngestorConfig,
    LexicalScoringConfig,
    MasterFacts,
    ScraperRunStatus,
    TrackProfile,
    UserProfile,
)
from app.shared.db import init_db

_LINKEDIN_CARD_HTML = """
<html><body>
  <div class="base-search-card" data-entity-urn="urn:li:jobPosting:4123456789">
    <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/python-dev-4123456789"></a>
    <h3 class="base-search-card__title">Desarrollador Python</h3>
    <h4 class="base-search-card__subtitle">Acme Tech</h4>
    <span class="job-search-card__location">Buenos Aires, Argentina</span>
    <time datetime="2026-12-30">hace 1 día</time>
  </div>
</body></html>
"""

_LINKEDIN_DETAIL_HTML = """
<html><body>
  <div class="show-more-less-html__markup">
    <p>Experiencia con Python, FastAPI y SQLite.</p>
  </div>
</body></html>
"""


def _build_bundle(tmp_path: Path, ingestor_cfg: IngestorConfig) -> RuntimeBundle:
    data_dir = tmp_path / "data"
    config_path = data_dir / "config.yaml"
    db_path = data_dir / "jobs.sqlite"
    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=config_path,
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="mock",
    )
    app_cfg = AppYamlConfig(
        app={"timezone": "UTC", "default_currency": "USD", "default_locale": "es"},
        hermes=HermesConfig(provider="mock"),
        ingestors=[ingestor_cfg],
    )
    user = UserProfile(user_id="test-user", display_name="Test User", cv_enabled=False)
    track = TrackProfile(
        track_id="backend",
        display_name="Backend",
        enabled=True,
        is_default=True,
        target_roles=["Desarrollador Python"],
        locations=["Buenos Aires"],
        ingestors=[ingestor_cfg.id],
        lexical_scoring=LexicalScoringConfig(
            keyword_weights={"python": 5.0},
            min_score=0.0,
            max_active_days=30,
        ),
    )
    return RuntimeBundle(
        env=env,
        config=app_cfg,
        user=user,
        master_facts=MasterFacts(),
        tracks={track.track_id: track},
    )


def test_fetch_html_with_status_recovers_after_429_respecting_and_capping_retry_after() -> None:
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "12"}),
            httpx.Response(429, headers={"Retry-After": "999"}),
            httpx.Response(200, text="<html>ok</html>"),
        ]
    )
    waits: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        return next(responses)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = fetch_html_with_status(
            client,
            "https://linkedin.test/search",
            max_retries=3,
            retry_backoff_seconds=2.0,
            max_retry_after_seconds=30.0,
            sleep_fn=waits.append,
        )

    assert isinstance(result, HtmlFetchResult)
    assert result.content == b"<html>ok</html>"
    assert result.status_code == 200
    assert result.attempts == 3
    assert result.rate_limited is False
    assert result.error is None
    assert waits == [12.0, 30.0]


def test_fetch_html_with_status_exponential_backoff_for_429_and_503_without_retry_after() -> None:
    responses = iter(
        [
            httpx.Response(429),
            httpx.Response(503, headers={"Retry-After": "not-a-number"}),
            httpx.Response(429),
            httpx.Response(200, text="<html>recovered</html>"),
        ]
    )
    waits: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        return next(responses)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = fetch_html_with_status(
            client,
            "https://linkedin.test/search",
            max_retries=3,
            retry_backoff_seconds=4.0,
            max_retry_after_seconds=60.0,
            sleep_fn=waits.append,
        )

    assert result.content == b"<html>recovered</html>"
    assert result.status_code == 200
    assert result.attempts == 4
    assert result.rate_limited is False
    assert len(waits) == 3
    assert 4.0 <= waits[0] <= 5.0
    assert 8.0 <= waits[1] <= 9.0
    assert 16.0 <= waits[2] <= 17.0
    assert waits[0] < waits[1] < waits[2]


def test_linkedin_persistent_429_aborts_early_and_pipeline_marks_error(tmp_path: Path) -> None:
    requested_keywords: list[str] = []
    waits: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        qs = parse_qs(urlsplit(str(request.url)).query)
        requested_keywords.append(qs.get("keywords", [""])[0])
        return httpx.Response(429)

    cfg = IngestorConfig(
        id="linkedin-guest",
        type="linkedin_guest",
        enabled=True,
        params={
            "base_url": "https://linkedin.test/search",
            "queries": [
                {"keywords": "python 1", "location": "Argentina"},
                {"keywords": "python 2", "location": "Argentina"},
                {"keywords": "python 3", "location": "Argentina"},
                {"keywords": "python 4", "location": "Argentina"},
            ],
            "min_delay": 0.0,
            "max_delay": 0.0,
            "max_retries": 1,
            "retry_backoff_seconds": 2.0,
            "max_retry_after_seconds": 10.0,
            "max_consecutive_rate_limits": 2,
        },
    )
    ingestor = LinkedInGuestIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=waits.append,
    )
    bundle = _build_bundle(tmp_path, cfg)
    events: list[PipelineProgressEvent] = []

    report = run_ingestion_pipeline(
        bundle,
        dry_run=False,
        ingestors=[ingestor],
        clean_before=False,
        recalculate_after=False,
        on_event=events.append,
    )

    # 2 consecutive rate-limited queries x (1 initial + 1 retry) = 4 requests;
    # queries 3 and 4 are skipped due to early abort.
    assert requested_keywords == ["python 1", "python 1", "python 2", "python 2"]
    assert len(waits) == 2
    assert ingestor.last_run_warning is not None
    assert "2 de 4" in ingestor.last_run_warning
    assert "HTTP 429" in ingestor.last_run_warning
    assert "interrumpió temprano" in ingestor.last_run_warning

    assert len(report.runs) == 1
    run_summary = report.runs[0]
    assert run_summary.status == ScraperRunStatus.ERROR.value
    assert run_summary.items_fetched == 0
    assert run_summary.error_message == ingestor.last_run_warning

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        row = conn.execute(
            "SELECT status, items_fetched, error_message FROM scraper_runs WHERE ingestor_id = ?;",
            ("linkedin-guest",),
        ).fetchone()
    finally:
        conn.close()

    assert row is not None
    assert row["status"] == ScraperRunStatus.ERROR.value
    assert row["items_fetched"] == 0
    assert row["error_message"] == ingestor.last_run_warning

    done_events = [e for e in events if e.stage == "ingestor_done"]
    assert len(done_events) == 1
    assert done_events[0].metrics["status"] == ScraperRunStatus.ERROR.value
    assert done_events[0].metrics["error"] == ingestor.last_run_warning
    assert done_events[0].metrics["warning"] is None
    assert "error (" in done_events[0].message


def test_linkedin_partial_degradation_persists_success_with_warning_and_sse_metric(
    tmp_path: Path,
) -> None:
    waits: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        qs = parse_qs(urlsplit(str(request.url)).query)
        kw = qs.get("keywords", [""])[0]
        if kw == "python ok":
            return httpx.Response(200, text=_LINKEDIN_CARD_HTML)
        return httpx.Response(429, headers={"Retry-After": "3"})

    cfg = IngestorConfig(
        id="linkedin-guest",
        type="linkedin_guest",
        enabled=True,
        params={
            "base_url": "https://linkedin.test/search",
            "queries": [
                {"keywords": "python ok", "location": "Buenos Aires, Argentina"},
                {"keywords": "python limited", "location": "Buenos Aires, Argentina"},
            ],
            "min_delay": 0.0,
            "max_delay": 0.0,
            "max_retries": 1,
            "retry_backoff_seconds": 2.0,
            "max_consecutive_rate_limits": 3,
        },
    )
    ingestor = LinkedInGuestIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=waits.append,
    )
    bundle = _build_bundle(tmp_path, cfg)
    events: list[PipelineProgressEvent] = []

    report = run_ingestion_pipeline(
        bundle,
        dry_run=False,
        ingestors=[ingestor],
        clean_before=False,
        recalculate_after=False,
        on_event=events.append,
    )

    assert waits == [3.0]
    assert ingestor.last_run_warning == "LinkedIn limitó 1 de 2 consultas (HTTP 429)."

    assert len(report.runs) == 1
    run_summary = report.runs[0]
    assert run_summary.status == ScraperRunStatus.SUCCESS.value
    assert run_summary.items_fetched == 1
    assert run_summary.items_new == 1
    assert run_summary.error_message == ingestor.last_run_warning

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        row = conn.execute(
            "SELECT status, items_fetched, error_message FROM scraper_runs WHERE ingestor_id = ?;",
            ("linkedin-guest",),
        ).fetchone()
    finally:
        conn.close()

    assert row is not None
    assert row["status"] == ScraperRunStatus.SUCCESS.value
    assert row["items_fetched"] == 1
    assert row["error_message"] == ingestor.last_run_warning

    done_events = [e for e in events if e.stage == "ingestor_done"]
    assert len(done_events) == 1
    assert done_events[0].metrics["status"] == ScraperRunStatus.SUCCESS.value
    assert done_events[0].metrics["warning"] == ingestor.last_run_warning
    assert done_events[0].metrics["error"] is None
    assert "(aviso:" in done_events[0].message


def test_fetch_html_content_backward_compatibility_and_linkedin_detail_retry() -> None:
    detail_responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "1"}),
            httpx.Response(200, text=_LINKEDIN_DETAIL_HTML),
        ]
    )
    waits: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ok":
            return httpx.Response(200, text="hola")
        if request.url.path == "/fail":
            return httpx.Response(500, text="boom")
        return next(detail_responses)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        ok_bytes = fetch_html_content(client, "https://portal.test/ok", sleep_fn=waits.append)
        fail_bytes = fetch_html_content(client, "https://portal.test/fail", sleep_fn=waits.append)
        assert ok_bytes == b"hola"
        assert fail_bytes is None

    cfg = IngestorConfig(
        id="linkedin-guest",
        type="linkedin_guest",
        enabled=True,
        params={
            "detail_base_url": "https://linkedin.test/jobs-guest/jobs/api/jobPosting",
            "min_delay": 0.0,
            "max_delay": 0.0,
            "max_retries": 2,
        },
    )
    ingestor = LinkedInGuestIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=waits.append,
    )
    detail = ingestor.fetch_detail("https://www.linkedin.com/jobs/view/python-dev-4123456789")
    assert detail is not None
    assert "FastAPI y SQLite" in detail
    assert waits == [1.0]


def test_fetch_html_with_status_non_retryable_and_network_error_and_warning_reset() -> None:
    waits: list[float] = []
    mode = {"status": 429}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/not-found":
            return httpx.Response(404)
        if request.url.path == "/net-err":
            raise httpx.ConnectError("connection reset", request=request)
        if mode["status"] == 429:
            return httpx.Response(429)
        return httpx.Response(200, text=_LINKEDIN_CARD_HTML)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        not_found = fetch_html_with_status(
            client,
            "https://portal.test/not-found",
            max_retries=2,
            sleep_fn=waits.append,
        )
        net_err = fetch_html_with_status(
            client,
            "https://portal.test/net-err",
            max_retries=2,
            sleep_fn=waits.append,
        )

    assert not_found.content is None
    assert not_found.status_code == 404
    assert not_found.attempts == 1
    assert not_found.rate_limited is False
    assert not_found.error is not None

    assert net_err.content is None
    assert net_err.status_code is None
    assert net_err.attempts == 1
    assert net_err.rate_limited is False
    assert net_err.error is not None
    assert waits == []

    cfg = IngestorConfig(
        id="linkedin-guest",
        type="linkedin_guest",
        enabled=True,
        params={
            "base_url": "https://linkedin.test/search",
            "queries": [{"keywords": "python", "location": "Argentina"}],
            "min_delay": 0.0,
            "max_delay": 0.0,
            "max_retries": 0,
        },
    )
    ingestor = LinkedInGuestIngestor(
        cfg,
        EnvSettings(_env_file=None),
        transport=httpx.MockTransport(handler),
        sleep_fn=waits.append,
    )
    assert ingestor.fetch() == []
    assert ingestor.last_run_warning is not None

    mode["status"] = 200
    offers = ingestor.fetch()
    assert len(offers) == 1
    assert ingestor.last_run_warning is None
