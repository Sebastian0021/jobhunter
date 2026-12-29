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


def _create_multi_user_cli_workspace(tmp_path: Path) -> tuple[Path, Path]:
    data_dir = tmp_path / "data"
    config_path = data_dir / "config.yaml"
    db_path = data_dir / "jobs.sqlite"
    env_path = tmp_path / ".env"

    cfg = AppYamlConfig(
        app={
            "timezone": "UTC",
            "default_currency": "USD",
            "default_locale": "en",
            "data_dir": str(data_dir),
            "tracks_dir": str(data_dir / "profiles" / "tracks"),
            "master_facts_path": str(data_dir / "profiles" / "master_facts.yaml"),
        },
        scheduler=SchedulerConfig(excluded_utc_windows=[]),
        hermes=HermesConfig(provider="mock"),
        ingestors=[
            IngestorConfig(id="public-json-api", type="json_api", enabled=False, params={}),
        ],
    )
    save_app_config_yaml(cfg.model_dump(mode="json"), config_path)
    env_path.write_text(
        "\n".join(
            [
                f"JOBHUNTER_DATA_DIR={data_dir}",
                f"JOBHUNTER_CONFIG_PATH={config_path}",
                f"JOBHUNTER_DB_PATH={db_path}",
                "LLM_PROVIDER=mock",
                "TELEGRAM_OWNER_USER_ID=444555666",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return env_path, data_dir


def test_cli_multi_user_crud_and_scoped_profile_saves(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env_path, data_dir = _create_multi_user_cli_workspace(tmp_path)

    # Create two isolated users
    rc_a = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "user",
            "create",
            "--user-id",
            "alpha",
            "--display-name",
            "Alpha User",
            "--cv-enabled",
            "--default-max-active-days",
            "10",
            "--actor-user-id",
            "444555666",
            "--require-owner",
        ]
    )
    assert rc_a == 0
    created_a = json.loads(capsys.readouterr().out)
    assert created_a["user_id"] == "alpha"
    assert created_a["cv_enabled"] is True

    rc_b = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "user",
            "create",
            "--user-id",
            "beta",
            "--display-name",
            "Beta User",
            "--no-cv",
            "--default-max-active-days",
            "7",
        ]
    )
    assert rc_b == 0
    created_b = json.loads(capsys.readouterr().out)
    assert created_b["user_id"] == "beta"
    assert created_b["cv_enabled"] is False
    assert created_b["default_max_active_days"] == 7

    # List users
    rc_list = hermes_cli_main(["--env-file", str(env_path), "user", "list"])
    assert rc_list == 0
    listed = json.loads(capsys.readouterr().out)
    assert [u["user_id"] for u in listed["users"]] == ["alpha", "beta"]

    # Save master facts and track scoped to --user alpha (auto-assigns missing evidence_id)
    facts_file = tmp_path / "alpha_facts.yaml"
    facts_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "experience": [
                    {
                        "organization": "Acme",
                        "role": "Backend Engineer",
                        "start_date": "2023-01",
                        "end_date": "present",
                        "highlights": [{"text": "Built APIs", "metrics": []}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    rc_facts = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "--user",
            "alpha",
            "profile-save-facts",
            "--input",
            str(facts_file),
            "--actor-user-id",
            "444555666",
        ]
    )
    assert rc_facts == 0
    facts_out = json.loads(capsys.readouterr().out)
    assert facts_out["saved"] is True
    assert facts_out["evidence_count"] == 2
    assert (data_dir / "users" / "alpha" / "master_facts.yaml").is_file()

    track_file = tmp_path / "main_track.json"
    track_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "track_id": "main",
                "display_name": "Main Track",
                "enabled": True,
                "is_default": True,
                "target_roles": ["Backend Engineer"],
                "lexical_scoring": {"max_active_days": 7, "enforce_max_active_days": True},
            }
        ),
        encoding="utf-8",
    )
    rc_track = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "profile-save-track",
            "--user",
            "alpha",
            "--input",
            str(track_file),
            "--actor-user-id",
            "444555666",
        ]
    )
    assert rc_track == 0
    assert (data_dir / "users" / "alpha" / "tracks" / "main.yaml").is_file()
    assert not (data_dir / "users" / "beta" / "tracks" / "main.yaml").exists()


def test_cli_multi_user_ops_top_stats_apply_reject_clean_recalc(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from datetime import timedelta

    from app.shared.config import load_user_bundle

    env_path, data_dir = _create_multi_user_cli_workspace(tmp_path)
    for uid, name in (("alpha", "Alpha"), ("beta", "Beta")):
        assert (
            hermes_cli_main(
                [
                    "--env-file",
                    str(env_path),
                    "user",
                    "create",
                    "--user-id",
                    uid,
                    "--display-name",
                    name,
                ]
            )
            == 0
        )
        _ = capsys.readouterr()
        track_file = tmp_path / f"{uid}_track.json"
        track_file.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "track_id": "main",
                    "display_name": f"{name} Main",
                    "enabled": True,
                    "is_default": True,
                    "target_roles": ["Developer"],
                    "lexical_scoring": {"max_active_days": 7, "enforce_max_active_days": False},
                }
            ),
            encoding="utf-8",
        )
        assert (
            hermes_cli_main(
                [
                    "--env-file",
                    str(env_path),
                    "--user",
                    uid,
                    "profile-save-track",
                    "--input",
                    str(track_file),
                ]
            )
            == 0
        )
        _ = capsys.readouterr()

    env = EnvSettings(_env_file=env_path)
    now = datetime.now(UTC)
    offers = [
        JobOffer(
            source_id="public-json-api",
            external_id="op-fresh-1",
            dedup_hash=compute_dedup_hash(
                "public-json-api", "Python Developer", "Org One", "https://example.org/op-1"
            ),
            title="Python Developer",
            company="Org One",
            url="https://example.org/op-1",
            work_mode=WorkMode.REMOTE,
            published_at=now - timedelta(days=1),
            description_raw="Python Developer remote role.",
        ),
        JobOffer(
            source_id="public-json-api",
            external_id="op-fresh-2",
            dedup_hash=compute_dedup_hash(
                "public-json-api", "Backend Developer", "Org Two", "https://example.org/op-2"
            ),
            title="Backend Developer",
            company="Org Two",
            url="https://example.org/op-2",
            work_mode=WorkMode.REMOTE,
            published_at=now - timedelta(days=1),
            description_raw="Backend Developer remote role.",
        ),
        JobOffer(
            source_id="public-json-api",
            external_id="op-old",
            dedup_hash=compute_dedup_hash(
                "public-json-api", "Old Developer", "Org Old", "https://example.org/op-old"
            ),
            title="Old Developer",
            company="Org Old",
            url="https://example.org/op-old",
            work_mode=WorkMode.REMOTE,
            published_at=now - timedelta(days=20),
            description_raw="Old Developer remote role.",
        ),
    ]
    for uid in ("alpha", "beta"):
        run_ingestion_pipeline(
            load_user_bundle(env, user_id=uid),
            dry_run=False,
            clean_before=False,
            ingestors=[StaticTestIngestor("public-json-api", offers)],
        )

    # top for alpha shows 3 offers with links
    rc_top = hermes_cli_main(
        ["--env-file", str(env_path), "top", "--user", "alpha", "--count", "10"]
    )
    assert rc_top == 0
    top_data = json.loads(capsys.readouterr().out)
    assert top_data["user_id"] == "alpha"
    assert top_data["track_id"] == "main"
    assert len(top_data["items"]) == 3
    assert all(item["url"].startswith("https://") for item in top_data["items"])
    by_title = {item["title"]: item["job_id"] for item in top_data["items"]}

    # apply to op-fresh-1 for alpha
    rc_apply = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "apply",
            "--user",
            "alpha",
            str(by_title["Python Developer"]),
        ]
    )
    assert rc_apply == 0
    applied_out = json.loads(capsys.readouterr().out)
    assert applied_out["status"] == "applied"
    assert applied_out["user_id"] == "alpha"

    # reject op-fresh-2 permanently for alpha
    rc_reject = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "reject",
            "--user",
            "alpha",
            str(by_title["Backend Developer"]),
        ]
    )
    assert rc_reject == 0
    rejected_out = json.loads(capsys.readouterr().out)
    assert rejected_out["rejected"] is True

    # clean expired for alpha removes op-old (1 match), keeps applied + does not affect beta
    rc_clean = hermes_cli_main(
        ["--env-file", str(env_path), "--user", "alpha", "clean", "--max-days", "7"]
    )
    assert rc_clean == 0
    clean_out = json.loads(capsys.readouterr().out)
    assert clean_out["user_id"] == "alpha"
    assert clean_out["removed_matches"] == 1

    # stats for alpha vs beta confirm strict isolation
    rc_stats_a = hermes_cli_main(["--env-file", str(env_path), "stats", "--user", "alpha"])
    assert rc_stats_a == 0
    stats_a = json.loads(capsys.readouterr().out)
    assert stats_a["user_id"] == "alpha"
    assert stats_a["applied"] == 1
    assert stats_a["rejected_permanent"] == 1
    assert stats_a["review_pending"] == 0

    rc_stats_b = hermes_cli_main(["--env-file", str(env_path), "stats", "--user", "beta"])
    assert rc_stats_b == 0
    stats_b = json.loads(capsys.readouterr().out)
    assert stats_b["user_id"] == "beta"
    assert stats_b["applied"] == 0
    assert stats_b["rejected_permanent"] == 0
    assert stats_b["review_pending"] == 3

    # recalculate-scores scoped to --user beta
    rc_recalc = hermes_cli_main(
        ["--env-file", str(env_path), "recalculate-scores", "--user", "beta"]
    )
    assert rc_recalc == 0
    recalc_out = json.loads(capsys.readouterr().out)
    assert recalc_out["updated_matches"] == 3

    # ingest accepts --user and --ingestor flag cleanly
    rc_ingest = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "ingest",
            "--user",
            "alpha",
            "--ingestor",
            "public-json-api",
            "--dry-run",
        ]
    )
    assert rc_ingest == 0
    ingest_out = json.loads(capsys.readouterr().out)
    assert ingest_out["dry_run"] is True
    assert (data_dir / "users" / "alpha" / "user.yaml").is_file()
