from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app.backend.ingestors.base import compute_dedup_hash
from app.backend.llm.hermes_client import HermesClient
from app.backend.pipeline import run_ingestion_pipeline
from app.hermes.guard import TelegramAuthError
from app.hermes.optimizer import (
    ProposalActionType,
    ProposalStatus,
    collect_optimization_metrics,
    generate_optimization_proposals,
    resolve_proposal_decision,
)
from app.hermes.profiles import (
    save_app_config_yaml,
    save_master_facts_yaml,
    save_track_profile_yaml,
)
from app.shared.config import (
    EnvSettings,
    RuntimeBundle,
    load_app_config,
    load_master_facts,
    load_runtime_bundle,
    load_tracks,
)
from app.shared.contracts import (
    AppYamlConfig,
    HermesConfig,
    IngestorConfig,
    JobOffer,
    ScoreGrade,
    ScraperRunStatus,
    WorkMode,
)
from app.shared.db import init_db, write_transaction
from app.tests.conftest import StaticTestIngestor

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


def _seed_workspace(tmp_path: Path, *, owner_id: str = "777888999") -> RuntimeBundle:
    data_dir = tmp_path / "data"
    tracks_dir = data_dir / "profiles" / "tracks"
    facts_path = data_dir / "profiles" / "master_facts.yaml"
    config_path = data_dir / "config.yaml"
    db_path = data_dir / "jobs.sqlite"

    config = AppYamlConfig(
        app={
            "timezone": "UTC",
            "default_currency": "USD",
            "default_locale": "en",
            "data_dir": str(data_dir),
            "tracks_dir": str(tracks_dir),
            "master_facts_path": str(facts_path),
        },
        hermes=HermesConfig(provider="mock"),
        ingestors=[
            IngestorConfig(id="public-json-api", type="json_api", enabled=True, params={}),
            IngestorConfig(id="broken-feed", type="json_api", enabled=True, params={}),
        ],
    )
    save_app_config_yaml(config.model_dump(mode="json"), config_path)

    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")
    save_master_facts_yaml(facts.model_dump(mode="json"), facts_path)

    for track in load_tracks(FIXTURES_DIR / "profiles" / "tracks").values():
        save_track_profile_yaml(track.model_dump(mode="json"), tracks_dir, db_path=db_path)

    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=config_path,
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="mock",
        TELEGRAM_OWNER_USER_ID=owner_id,
    )
    return load_runtime_bundle(env)


def test_collect_optimization_metrics_handles_blank_zero_tracks(tmp_path: Path) -> None:
    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=tmp_path / "data",
        JOBHUNTER_CONFIG_PATH=tmp_path / "data" / "config.yaml",
        JOBHUNTER_DB_PATH=tmp_path / "data" / "jobs.sqlite",
        LLM_PROVIDER="mock",
    )
    bundle = load_runtime_bundle(env)
    snapshot = collect_optimization_metrics(bundle)
    assert snapshot.total_jobs == 0
    assert snapshot.tracks == []
    assert snapshot.ingestors == []

    report = generate_optimization_proposals(bundle)
    assert report.proposals == []
    assert (
        "0 perfiles" in report.telegram_message.lower()
        or "perfil" in report.telegram_message.lower()
    )


def test_optimizer_uses_optimizer_model_role_and_strips_pii(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _seed_workspace(tmp_path)
    monkeypatch.setenv("CANDIDATE_EMAIL", "private@example.org")
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "sk-opt-key")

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
        captured_calls.append((argv, env))
        payload = {
            "summary": "Detected recurring missing keyword SQLite and failing ingestor.",
            "proposals": [
                {
                    "action_type": "add_preferred_keyword",
                    "target_track_id": "backend-systems",
                    "target_ingestor_id": None,
                    "value": "SQLite",
                    "title": "Agregar keyword preferida SQLite a backend-systems",
                    "rationale": "Aparece en ofertas relevantes y existe en master_facts.",
                    "evidence_summary": "3 ofertas recientes mencionan SQLite.",
                }
            ],
        }
        return subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=json.dumps(payload),
            stderr="",
        )

    hermes_client = HermesClient(
        config=HermesConfig(provider="hermes", model_provider="opencode-go"),
        hermes_bin="hermes",
        runner=fake_runner,
    )
    report = generate_optimization_proposals(bundle, client=hermes_client)

    assert len(captured_calls) == 1
    argv, child_env = captured_calls[0]
    assert argv[:6] == [
        "hermes",
        "chat",
        "--provider",
        "opencode-go",
        "--model",
        "kimi-k3",
    ]
    assert "career-optimizer" in argv[8]
    assert "private@example.org" not in argv[8]
    assert "CANDIDATE_EMAIL" not in child_env
    assert report.model_used == "kimi-k3"
    assert len(report.proposals) == 1
    prop = report.proposals[0]
    assert prop.action_type == ProposalActionType.ADD_PREFERRED_KEYWORD
    assert prop.status == ProposalStatus.PENDING
    assert [btn.callback_data for btn in prop.inline_buttons] == [
        f"opt:approve:{prop.proposal_id}",
        f"opt:reject:{prop.proposal_id}",
    ]


def test_mock_optimizer_and_owner_verified_approval_mutates_yaml_once(tmp_path: Path) -> None:
    bundle = _seed_workspace(tmp_path, owner_id="555000111")

    offers = [
        JobOffer(
            source_id="public-json-api",
            external_id=f"ext-{i}",
            dedup_hash=compute_dedup_hash(
                "public-json-api",
                f"Backend Engineer {i}",
                f"Acme {i}",
                f"https://example.org/jobs/{i}",
            ),
            title=f"Backend Engineer {i}",
            company=f"Acme {i}",
            url=f"https://example.org/jobs/{i}",
            work_mode=WorkMode.REMOTE,
            description_raw="Python and SQL APIs with Docker containers.",
        )
        for i in range(1, 3)
    ]
    run_ingestion_pipeline(
        bundle,
        dry_run=False,
        ingestors=[StaticTestIngestor("public-json-api", offers)],
    )

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        with write_transaction(conn):
            conn.execute(
                """
                UPDATE job_matches
                SET score_grade = ?,
                    score_numeric = 82.0,
                    ats_keywords_missing_json = ?,
                    scored_at = '2026-12-27T10:00:00Z'
                WHERE track_id = 'backend-systems';
                """,
                (ScoreGrade.B.value, json.dumps(["SQLite"])),
            )
            for idx in range(2):
                conn.execute(
                    """
                    INSERT INTO scraper_runs
                        (ingestor_id, status, started_at, finished_at, items_fetched,
                         items_new, error_message)
                    VALUES ('broken-feed', ?, ?, ?, 0, 0, 'timeout');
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
    action_types = {p.action_type for p in report.proposals}
    assert ProposalActionType.ADD_PREFERRED_KEYWORD in action_types
    assert ProposalActionType.DISABLE_INGESTOR in action_types

    kw_prop = next(
        p for p in report.proposals if p.action_type == ProposalActionType.ADD_PREFERRED_KEYWORD
    )
    ing_prop = next(
        p for p in report.proposals if p.action_type == ProposalActionType.DISABLE_INGESTOR
    )

    # Unauthorized Telegram user is rejected fail-closed
    with pytest.raises(TelegramAuthError):
        resolve_proposal_decision(
            bundle,
            callback_data=f"opt:approve:{kw_prop.proposal_id}",
            actor_user_id="999999999",
        )

    # Authorized owner approves keyword addition
    approved_kw = resolve_proposal_decision(
        bundle,
        callback_data=f"opt:approve:{kw_prop.proposal_id}",
        actor_user_id="555000111",
    )
    assert approved_kw.status == ProposalStatus.APPLIED
    updated_tracks = load_tracks(Path(bundle.config.app.tracks_dir))
    assert "SQLite" in updated_tracks["backend-systems"].preferred_keywords

    # Re-applying the same proposal fails cleanly without duplicating
    with pytest.raises(ValueError, match="already resolved"):
        resolve_proposal_decision(
            bundle,
            callback_data=f"opt:approve:{kw_prop.proposal_id}",
            actor_user_id="555000111",
        )

    # Authorized owner approves disabling broken ingestor
    approved_ing = resolve_proposal_decision(
        bundle,
        callback_data=f"opt:approve:{ing_prop.proposal_id}",
        actor_user_id="555000111",
    )
    assert approved_ing.status == ProposalStatus.APPLIED
    updated_cfg = load_app_config(bundle.env.jobhunter_config_path)
    broken_cfg = next(i for i in updated_cfg.ingestors if i.id == "broken-feed")
    assert broken_cfg.enabled is False


def test_multi_user_optimizer_isolates_proposals_and_updates_user_track(tmp_path: Path) -> None:
    from app.hermes.optimizer import proposals_store_path
    from app.hermes.profiles import save_user_profile_yaml
    from app.shared.config import load_user_bundle

    data_dir = tmp_path / "data"
    users_dir = data_dir / "users"
    config_path = data_dir / "config.yaml"
    db_path = data_dir / "jobs.sqlite"

    save_app_config_yaml(
        {
            "schema_version": 1,
            "app": {"timezone": "UTC", "data_dir": str(data_dir)},
            "hermes": {"provider": "mock", "model_provider": "opencode-go"},
            "ingestors": [{"id": "public-json-api", "type": "json_api", "enabled": True}],
        },
        config_path,
    )
    for uid in ("user-a", "user-b"):
        save_user_profile_yaml(
            {"schema_version": 1, "user_id": uid, "display_name": uid},
            users_dir,
            db_path=db_path,
        )
        save_master_facts_yaml(
            {
                "schema_version": 1,
                "skills": [
                    {
                        "evidence_id": "EVIDENCE:SKILL-01",
                        "category": "Backend",
                        "items": ["Python", "SQLite"],
                        "tags": ["backend"],
                    }
                ],
            },
            users_dir / uid / "master_facts.yaml",
        )
        save_track_profile_yaml(
            {
                "schema_version": 1,
                "track_id": "main",
                "display_name": f"{uid} main",
                "enabled": True,
                "required_keywords": ["Python"],
                "preferred_keywords": [],
                "dealbreakers": [],
                "ingestors": ["public-json-api"],
            },
            users_dir / uid / "tracks",
            db_path=db_path,
            user_id=uid,
        )

    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=data_dir,
        JOBHUNTER_CONFIG_PATH=config_path,
        JOBHUNTER_DB_PATH=db_path,
        LLM_PROVIDER="mock",
        TELEGRAM_OWNER_USER_ID="555000111",
    )
    bundle_a = load_user_bundle(env, user_id="user-a")
    bundle_b = load_user_bundle(env, user_id="user-b")

    offers = [
        JobOffer(
            source_id="public-json-api",
            external_id=f"shared-{i}",
            dedup_hash=compute_dedup_hash(
                "public-json-api",
                f"Python Engineer {i}",
                f"Acme {i}",
                f"https://example.org/jobs/shared-{i}",
            ),
            title=f"Python Engineer {i}",
            company=f"Acme {i}",
            url=f"https://example.org/jobs/shared-{i}",
            work_mode=WorkMode.REMOTE,
            description_raw="Python backend with SQLite.",
        )
        for i in range(1, 3)
    ]
    for bundle in (bundle_a, bundle_b):
        run_ingestion_pipeline(
            bundle,
            dry_run=False,
            ingestors=[StaticTestIngestor("public-json-api", offers)],
        )
        conn = init_db(db_path)
        try:
            with write_transaction(conn):
                conn.execute(
                    """
                    UPDATE job_matches
                    SET score_grade = 'B', score_numeric = 80.0,
                        ats_keywords_missing_json = ?, scored_at = '2026-12-27T10:00:00Z'
                    WHERE user_id = ? AND track_id = 'main';
                    """,
                    (json.dumps(["SQLite"]), bundle.user.user_id),
                )
        finally:
            conn.close()

    report_a = generate_optimization_proposals(bundle_a)
    report_b = generate_optimization_proposals(bundle_b)
    assert proposals_store_path(data_dir, user_id="user-a") != proposals_store_path(
        data_dir, user_id="user-b"
    )
    prop_a = next(
        p for p in report_a.proposals if p.action_type == ProposalActionType.ADD_PREFERRED_KEYWORD
    )
    prop_b = next(
        p for p in report_b.proposals if p.action_type == ProposalActionType.ADD_PREFERRED_KEYWORD
    )

    resolved_a = resolve_proposal_decision(
        bundle_a,
        callback_data=f"opt:approve:{prop_a.proposal_id}",
        actor_user_id="555000111",
    )
    assert resolved_a.status == ProposalStatus.APPLIED
    assert "SQLite" in load_tracks(users_dir / "user-a" / "tracks")["main"].preferred_keywords
    assert "SQLite" not in load_tracks(users_dir / "user-b" / "tracks")["main"].preferred_keywords
    assert prop_b.status == ProposalStatus.PENDING
    # Resolving user-b's identical proposal_id still succeeds independently
    resolved_b = resolve_proposal_decision(
        bundle_b,
        callback_data=f"opt:approve:{prop_b.proposal_id}",
        actor_user_id="555000111",
    )
    assert resolved_b.status == ProposalStatus.APPLIED
    assert "SQLite" in load_tracks(users_dir / "user-b" / "tracks")["main"].preferred_keywords
