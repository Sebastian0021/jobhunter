from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.backend.ingestors.base import compute_dedup_hash
from app.backend.pipeline import run_ingestion_pipeline
from app.hermes.cli import main as hermes_cli_main
from app.hermes.digest import build_daily_digest, format_digest_telegram
from app.hermes.optimizer import generate_optimization_proposals
from app.hermes.profiles import (
    save_app_config_yaml,
    save_master_facts_yaml,
    save_track_profile_yaml,
)
from app.shared.config import (
    EnvSettings,
    RuntimeBundle,
    load_master_facts,
    load_runtime_bundle,
    load_tracks,
)
from app.shared.contracts import (
    AppYamlConfig,
    HermesConfig,
    IngestorConfig,
    JobOffer,
    SchedulerConfig,
    UtcExclusionWindow,
    WorkMode,
)
from app.tests.conftest import StaticTestIngestor

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


def _create_cli_workspace(
    tmp_path: Path,
    *,
    owner_id: str = "444555666",
    excluded_windows: list[UtcExclusionWindow] | None = None,
) -> tuple[Path, Path, RuntimeBundle]:
    data_dir = tmp_path / "data"
    tracks_dir = data_dir / "profiles" / "tracks"
    facts_path = data_dir / "profiles" / "master_facts.yaml"
    config_path = data_dir / "config.yaml"
    db_path = data_dir / "jobs.sqlite"
    env_path = tmp_path / ".env"

    cfg = AppYamlConfig(
        app={
            "timezone": "UTC",
            "default_currency": "USD",
            "default_locale": "en",
            "data_dir": str(data_dir),
            "tracks_dir": str(tracks_dir),
            "master_facts_path": str(facts_path),
        },
        scheduler=SchedulerConfig(excluded_utc_windows=excluded_windows or []),
        hermes=HermesConfig(provider="mock"),
        ingestors=[
            IngestorConfig(id="public-json-api", type="json_api", enabled=False, params={}),
        ],
    )
    save_app_config_yaml(cfg.model_dump(mode="json"), config_path)
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    save_master_facts_yaml(facts.model_dump(mode="json"), facts_path)
    for track in load_tracks(FIXTURES_DIR / "profiles" / "tracks").values():
        save_track_profile_yaml(track.model_dump(mode="json"), tracks_dir, db_path=db_path)

    env_path.write_text(
        "\n".join(
            [
                f"JOBHUNTER_DATA_DIR={data_dir}",
                f"JOBHUNTER_CONFIG_PATH={config_path}",
                f"JOBHUNTER_DB_PATH={db_path}",
                "LLM_PROVIDER=mock",
                f"TELEGRAM_OWNER_USER_ID={owner_id}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    env = EnvSettings(_env_file=env_path)
    return env_path, config_path, load_runtime_bundle(env)


def test_build_daily_digest_blank_zero_tracks_invites_onboarding(tmp_path: Path) -> None:
    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=tmp_path / "data",
        JOBHUNTER_CONFIG_PATH=tmp_path / "data" / "config.yaml",
        JOBHUNTER_DB_PATH=tmp_path / "data" / "jobs.sqlite",
        LLM_PROVIDER="mock",
    )
    bundle = load_runtime_bundle(env)
    digest = build_daily_digest(bundle, dashboard_url="http://localhost:8000")
    assert digest["active_tracks"] == 0
    assert digest["tracks"] == []

    message = format_digest_telegram(digest)
    assert "profile-onboarding" in message or "onboarding" in message.lower()
    assert "http://localhost:8000" in message


def test_cli_digest_scores_pending_and_formats_telegram(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env_path, _, bundle = _create_cli_workspace(tmp_path)
    offer = JobOffer(
        source_id="public-json-api",
        external_id="dig-1",
        dedup_hash=compute_dedup_hash(
            "public-json-api",
            "Backend Engineer",
            "Northwind",
            "https://example.org/dig-1",
        ),
        title="Backend Engineer",
        company="Northwind",
        url="https://example.org/dig-1",
        work_mode=WorkMode.REMOTE,
        description_raw="Python, SQL and FastAPI microservices.",
    )
    run_ingestion_pipeline(
        bundle,
        dry_run=False,
        ingestors=[StaticTestIngestor("public-json-api", [offer])],
    )

    rc = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "digest",
            "--dashboard-url",
            "http://homelab.local:8000",
            "--format",
            "telegram",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "Backend Systems" in out
    assert "Backend Engineer" in out
    assert "Northwind" in out
    assert "http://homelab.local:8000" in out


def test_cli_ingest_respects_quiet_window_and_dry_run(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    window = UtcExclusionWindow(
        days=["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        start_utc="00:00",
        end_utc="23:59",
    )
    env_path, _, _ = _create_cli_workspace(tmp_path, excluded_windows=[window])

    rc = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "ingest",
            "--dry-run",
            "--respect-quiet-hours",
            "--now-utc",
            datetime(2026, 12, 28, 12, 0, tzinfo=UTC).isoformat(),
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["skipped"] is True
    assert payload["reason"] == "excluded_utc_window"


def test_cli_profile_save_track_blocks_pii_and_enforces_owner_guard(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env_path, _, bundle = _create_cli_workspace(tmp_path, owner_id="444555666")
    track_file = tmp_path / "new_track.json"
    track_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "track_id": "data-analytics",
                "display_name": "Data Analytics",
                "enabled": True,
                "target_roles": ["Data Analyst"],
                "form_answers": {"introduction": "Email me at leaked@example.org"},
            }
        ),
        encoding="utf-8",
    )

    # Unauthorized actor blocked fail-closed
    rc_unauth = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "profile-save-track",
            "--input",
            str(track_file),
            "--actor-user-id",
            "111222333",
        ]
    )
    assert rc_unauth == 2
    _ = capsys.readouterr()

    # Authorized actor still blocked by anti-PII gate
    rc_pii = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "profile-save-track",
            "--input",
            str(track_file),
            "--actor-user-id",
            "444555666",
        ]
    )
    assert rc_pii == 1
    assert "PII" in capsys.readouterr().err

    # Clean payload succeeds and syncs
    track_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "track_id": "data-analytics",
                "display_name": "Data Analytics",
                "enabled": True,
                "target_roles": ["Data Analyst"],
            }
        ),
        encoding="utf-8",
    )
    rc_ok = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "profile-save-track",
            "--input",
            str(track_file),
            "--actor-user-id",
            "444555666",
        ]
    )
    assert rc_ok == 0
    saved = json.loads(capsys.readouterr().out)
    assert saved["track_id"] == "data-analytics"
    assert "data-analytics" in load_tracks(Path(bundle.config.app.tracks_dir))


def test_cli_proposal_decide_rejects_unauthorized_and_accepts_owner(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env_path, _, bundle = _create_cli_workspace(tmp_path, owner_id="444555666")
    # Seed a pending proposal via optimizer with a failing ingestor
    from app.shared.contracts import ScraperRunStatus
    from app.shared.db import init_db, write_transaction

    cfg = bundle.config.model_dump(mode="json")
    cfg["ingestors"][0]["enabled"] = True
    save_app_config_yaml(cfg, bundle.env.jobhunter_config_path)
    bundle = load_runtime_bundle(bundle.env)

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            for idx in range(2):
                conn.execute(
                    """
                    INSERT INTO scraper_runs
                        (ingestor_id, status, started_at, finished_at, items_fetched,
                         items_new, error_message)
                    VALUES ('public-json-api', ?, ?, ?, 0, 0, '500');
                    """,
                    (
                        ScraperRunStatus.ERROR.value,
                        f"2026-12-27T0{idx}:00:00Z",
                        f"2026-12-27T0{idx}:01:00Z",
                    ),
                )
    finally:
        conn.close()

    report = generate_optimization_proposals(bundle)
    assert len(report.proposals) == 1
    pid = report.proposals[0].proposal_id

    rc_bad = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "proposal-decide",
            "--callback",
            f"opt:reject:{pid}",
            "--actor-user-id",
            "999",
        ]
    )
    assert rc_bad == 2
    _ = capsys.readouterr()

    rc_ok = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "proposal-decide",
            "--callback",
            f"opt:reject:{pid}",
            "--actor-user-id",
            "444555666",
        ]
    )
    assert rc_ok == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "rejected"
