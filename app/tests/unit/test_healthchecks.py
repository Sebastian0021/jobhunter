from __future__ import annotations

import logging
from pathlib import Path

import httpx
import pytest

from app.backend.ingestors.base import BaseIngestor
from app.backend.observability.healthchecks import HealthchecksClient
from app.backend.pipeline import run_ingestion_pipeline
from app.shared.config import EnvSettings, RuntimeBundle
from app.shared.contracts import AppYamlConfig, JobOffer, MasterFacts


class _StubIngestor(BaseIngestor):
    def __init__(
        self,
        ingestor_id: str,
        offers: list[JobOffer] | None = None,
        error: Exception | None = None,
    ) -> None:
        self._ingestor_id = ingestor_id
        self._offers = offers or []
        self._error = error

    @property
    def ingestor_id(self) -> str:
        return self._ingestor_id

    def fetch(self) -> list[JobOffer]:
        if self._error is not None:
            raise self._error
        return list(self._offers)


def _make_bundle(tmp_path: Path, ping_url: str = "") -> RuntimeBundle:
    data_dir = tmp_path / "data"
    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=data_dir / "config.yaml",
        JOBHUNTER_DB_PATH=data_dir / "jobs.sqlite",
        HEALTHCHECKS_PING_URL=ping_url,
    )
    return RuntimeBundle(
        env=env,
        config=AppYamlConfig(),
        master_facts=MasterFacts(),
        tracks={},
    )


@pytest.mark.parametrize("raw_url", ["", "   ", "ftp://hc-ping.com/abc", "not-a-url"])
def test_healthchecks_client_disabled_for_empty_or_invalid_url(raw_url: str) -> None:
    called = False

    def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    client = HealthchecksClient(raw_url, transport=httpx.MockTransport(_handler))
    assert client.enabled is False
    assert client.ping_start() is False
    assert client.ping_success("ok") is False
    assert client.ping_fail("err") is False
    assert called is False


def test_healthchecks_client_formats_start_success_and_fail_urls() -> None:
    requests_seen: list[tuple[str, str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append((request.method, str(request.url), request.content.decode("utf-8")))
        return httpx.Response(200, text="OK")

    client = HealthchecksClient(
        "https://hc-ping.com/secret-uuid-999/",
        transport=httpx.MockTransport(_handler),
    )
    assert client.enabled is True
    assert client.ping_start() is True
    assert client.ping_success("fetched=5 new=2") is True
    assert client.ping_fail("failed_ingestors=portal_a") is True

    assert requests_seen == [
        ("GET", "https://hc-ping.com/secret-uuid-999/start", ""),
        ("POST", "https://hc-ping.com/secret-uuid-999", "fetched=5 new=2"),
        ("POST", "https://hc-ping.com/secret-uuid-999/fail", "failed_ingestors=portal_a"),
    ]


def test_healthchecks_client_is_non_blocking_and_never_leaks_secret_url(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret_uuid = "super-secret-hc-token-7741"
    secret_url = f"https://hc-ping.com/{secret_uuid}"

    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout(f"timeout reaching {request.url}")

    timeout_client = HealthchecksClient(
        secret_url,
        transport=httpx.MockTransport(_timeout_handler),
    )
    with caplog.at_level(logging.WARNING):
        assert timeout_client.ping_start() is False
        assert timeout_client.ping_success("ok") is False
        assert timeout_client.ping_fail("boom") is False

    def _server_error_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    error_client = HealthchecksClient(
        secret_url,
        transport=httpx.MockTransport(_server_error_handler),
    )
    with caplog.at_level(logging.WARNING):
        assert error_client.ping_success("ok") is False

    combined_logs = "\n".join(record.getMessage() for record in caplog.records)
    assert secret_uuid not in combined_logs
    assert "hc-ping.com" not in combined_logs


def test_pipeline_pings_start_and_success_on_healthy_run(tmp_path: Path) -> None:
    events: list[tuple[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        events.append((request.method, str(request.url)))
        return httpx.Response(200)

    hc = HealthchecksClient(
        "https://hc-ping.com/token-healthy",
        transport=httpx.MockTransport(_handler),
    )
    bundle = _make_bundle(tmp_path, ping_url="https://hc-ping.com/token-healthy")
    offer = JobOffer(
        source_id="stub_board",
        external_id="1",
        dedup_hash="stub-hash-0001",
        title="Backend Engineer",
        company="Acme",
        url="https://example.test/jobs/1",
        description_raw="Python SQLite FastAPI",
    )
    report = run_ingestion_pipeline(
        bundle,
        dry_run=False,
        ingestors=[_StubIngestor("stub_board", offers=[offer])],
        healthchecks_client=hc,
    )
    assert report.total_fetched == 1
    assert events == [
        ("GET", "https://hc-ping.com/token-healthy/start"),
        ("POST", "https://hc-ping.com/token-healthy"),
    ]


def test_pipeline_pings_fail_when_any_ingestor_errors(tmp_path: Path) -> None:
    events: list[tuple[str, str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        events.append((request.method, str(request.url), request.content.decode("utf-8")))
        return httpx.Response(200)

    hc = HealthchecksClient(
        "https://hc-ping.com/token-fail",
        transport=httpx.MockTransport(_handler),
    )
    bundle = _make_bundle(tmp_path, ping_url="https://hc-ping.com/token-fail")
    report = run_ingestion_pipeline(
        bundle,
        dry_run=False,
        ingestors=[
            _StubIngestor("broken_portal", error=RuntimeError("upstream 500")),
        ],
        healthchecks_client=hc,
    )
    assert report.runs[0].status == "error"
    assert len(events) == 2
    assert events[0][:2] == ("GET", "https://hc-ping.com/token-fail/start")
    assert events[1][:2] == ("POST", "https://hc-ping.com/token-fail/fail")
    assert "broken_portal" in events[1][2]


def test_pipeline_dry_run_never_sends_healthchecks_pings(tmp_path: Path) -> None:
    called = False

    def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    hc = HealthchecksClient(
        "https://hc-ping.com/token-dry",
        transport=httpx.MockTransport(_handler),
    )
    bundle = _make_bundle(tmp_path, ping_url="https://hc-ping.com/token-dry")
    run_ingestion_pipeline(
        bundle,
        dry_run=True,
        ingestors=[_StubIngestor("stub_board")],
        healthchecks_client=hc,
    )
    assert called is False
