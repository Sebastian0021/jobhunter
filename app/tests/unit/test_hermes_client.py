from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.backend.ingestors.base import BaseIngestor, compute_dedup_hash
from app.backend.llm.hermes_client import (
    HermesClient,
    HermesExecutionError,
    LlmPolicyError,
    UtcExclusionWindowError,
    build_sanitized_subprocess_env,
    is_in_excluded_utc_window,
    score_pending_matches,
)
from app.backend.pipeline import run_ingestion_pipeline
from app.shared.config import EnvSettings, RuntimeBundle, load_master_facts, load_tracks
from app.shared.contracts import (
    AppYamlConfig,
    HermesConfig,
    JobOffer,
    ModelTaskRole,
    SchedulerConfig,
    ScoreGrade,
    UtcExclusionWindow,
)
from app.shared.db import connect_db

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


class _StaticIngestor(BaseIngestor):
    def __init__(self, ingestor_id: str, offers: list[JobOffer]) -> None:
        self._id = ingestor_id
        self._offers = offers

    @property
    def ingestor_id(self) -> str:
        return self._id

    def fetch(self) -> list[JobOffer]:
        return list(self._offers)


def test_is_in_excluded_utc_window_defaults_empty_and_supports_custom_quiet_hours() -> None:
    default_scheduler = SchedulerConfig()
    monday_0230 = datetime(2026, 12, 28, 2, 30, tzinfo=UTC)
    assert is_in_excluded_utc_window(monday_0230, default_scheduler) is False

    custom_scheduler = SchedulerConfig(
        excluded_utc_windows=[
            UtcExclusionWindow(days=["mon"], start_utc="01:00", end_utc="04:00"),
        ]
    )
    monday_1200 = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    saturday_0230 = datetime(2026, 12, 26, 2, 30, tzinfo=UTC)

    assert is_in_excluded_utc_window(monday_0230, custom_scheduler) is True
    assert is_in_excluded_utc_window(monday_1200, custom_scheduler) is False
    assert is_in_excluded_utc_window(saturday_0230, custom_scheduler) is False


@pytest.mark.parametrize("forbidden_bin", ["agy", "/usr/local/bin/agy", "AGY.exe", "antigravity"])
def test_hermes_client_blocks_agy_cli_per_tos(forbidden_bin: str) -> None:
    with pytest.raises(LlmPolicyError, match="Forbidden CLI binary"):
        HermesClient(config=HermesConfig(provider="hermes"), hermes_bin=forbidden_bin)


def test_sanitized_subprocess_env_preserves_opencode_go_key_and_strips_pii() -> None:
    raw_env = {
        "PATH": "/usr/bin",
        "HOME": "/tmp/home",
        "HERMES_HOME": "/tmp/home/.hermes",
        "OPENCODE_GO_API_KEY": "sk-opengo-test",
        "CANDIDATE_FULL_NAME": "Secret Name",
        "CANDIDATE_EMAIL": "secret@example.org",
        "CANDIDATE_PHONE": "+1-415-555-2671",
        "IMAP_PASSWORD": "mail-secret",
        "TELEGRAM_BOT_TOKEN": "bot-secret",
        "APIFY_API_TOKEN": "apify-secret",
    }
    cleaned = build_sanitized_subprocess_env(raw_env)
    assert cleaned["PATH"] == "/usr/bin"
    assert cleaned["OPENCODE_GO_API_KEY"] == "sk-opengo-test"
    assert cleaned["HERMES_HOME"] == "/tmp/home/.hermes"
    for key in cleaned:
        assert not key.upper().startswith("CANDIDATE_")
    assert "IMAP_PASSWORD" not in cleaned
    assert "TELEGRAM_BOT_TOKEN" not in cleaned
    assert "APIFY_API_TOKEN" not in cleaned


def test_hermes_client_invokes_headless_opencode_go_and_parses_json_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CANDIDATE_EMAIL", "leaked@example.org")
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "sk-opengo-live")
    captured_calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_runner(
        argv: list[str],
        *,
        env: dict[str, str],
        timeout: int,
        capture_output: bool,
        text: bool,
        check: bool,
    ) -> subprocess.CompletedProcess[str]:
        assert timeout == 45
        assert capture_output is True
        assert text is True
        assert check is False
        captured_calls.append((argv, env))
        output = (
            "```json\n"
            + json.dumps(
                {
                    "score_grade": "A",
                    "score_numeric": 91.0,
                    "ats_keywords_matched": ["python", "sql", "fastapi"],
                    "ats_keywords_missing": ["docker"],
                    "rationale": "High technical alignment with verified evidence.",
                }
            )
            + "\n```"
        )
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout=output, stderr="")

    client = HermesClient(
        config=HermesConfig(provider="hermes", model_provider="opencode-go", timeout_seconds=45),
        hermes_bin="hermes",
        runner=fake_runner,
    )
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    offer = JobOffer(
        source_id="public-json-api",
        external_id="ext-1",
        dedup_hash=compute_dedup_hash(
            "public-json-api",
            "Backend Engineer",
            "Acme",
            "https://example.org/1",
        ),
        title="Backend Engineer",
        company="Acme",
        url="https://example.org/1",
        description_raw="Looking for Python, SQL, and FastAPI experience.",
    )

    result = client.score_offer(offer, tracks["backend-systems"], facts)

    assert result.score_grade == ScoreGrade.A
    assert result.score_numeric == 91.0
    assert len(captured_calls) == 1
    argv, child_env = captured_calls[0]
    assert argv[:8] == [
        "hermes",
        "chat",
        "--provider",
        "opencode-go",
        "--model",
        "glm-5.3",
        "--quiet",
        "-q",
    ]
    assert "ats-scorer" in argv[8]
    assert "leaked@example.org" not in argv[8]
    assert "CANDIDATE_EMAIL" not in child_env
    assert child_env["OPENCODE_GO_API_KEY"] == "sk-opengo-live"


def test_hermes_client_blocks_during_custom_quiet_window_when_requested() -> None:
    scheduler = SchedulerConfig(
        excluded_utc_windows=[
            UtcExclusionWindow(days=["mon"], start_utc="06:00", end_utc="10:00"),
        ]
    )
    client = HermesClient(config=HermesConfig(provider="mock"), scheduler=scheduler)
    inside_window = datetime(2026, 12, 28, 7, 30, tzinfo=UTC)
    with pytest.raises(UtcExclusionWindowError):
        client.run_json_task(
            ModelTaskRole.SCORING,
            "test prompt",
            respect_exclusion_windows=True,
            now_utc=inside_window,
        )


def test_hermes_client_raises_on_nonzero_exit() -> None:
    def failing_runner(
        argv: list[str],
        **_: object,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=argv, returncode=1, stdout="", stderr="boom")

    client = HermesClient(
        config=HermesConfig(provider="hermes"),
        runner=failing_runner,
    )
    with pytest.raises(HermesExecutionError, match="boom"):
        client.run_json_task(ModelTaskRole.EXTRACTION, "clean html")


def test_score_pending_matches_persists_outside_hermes_call(tmp_path: Path) -> None:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    db_path = tmp_path / "jobs.sqlite"
    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=tmp_path,
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="mock",
    )
    bundle = RuntimeBundle(
        env=env,
        config=AppYamlConfig(hermes=HermesConfig(provider="mock")),
        master_facts=facts,
        tracks=tracks,
    )

    offer = JobOffer(
        source_id="public-json-api",
        external_id="job-101",
        dedup_hash=compute_dedup_hash(
            "public-json-api",
            "Backend Engineer",
            "Northwind",
            "https://example.org/101",
        ),
        title="Backend Engineer",
        company="Northwind",
        url="https://example.org/101",
        work_mode="remote",
        description_raw="Build Python and SQL microservices with FastAPI.",
    )
    run_ingestion_pipeline(
        bundle,
        dry_run=False,
        ingestors=[_StaticIngestor("public-json-api", [offer])],
    )

    scored_count = score_pending_matches(bundle)
    assert scored_count == 1

    conn = connect_db(db_path)
    try:
        row = conn.execute(
            "SELECT score_grade, score_numeric, scored_at FROM job_matches "
            "WHERE track_id = 'backend-systems';"
        ).fetchone()
        assert row is not None
        assert row["score_grade"] in {"A", "B", "C"}
        assert row["score_numeric"] is not None
        assert row["scored_at"] is not None
    finally:
        conn.close()
