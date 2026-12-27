from __future__ import annotations

import stat
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.hermes.guard import (
    TelegramAuthError,
    assert_telegram_owner,
    parse_proposal_callback,
)
from app.hermes.profiles import (
    PiiViolationError,
    find_pii_hits,
    save_app_config_yaml,
    save_master_facts_yaml,
    save_track_profile_yaml,
    update_env_vars,
)
from app.shared.config import load_app_config, load_master_facts, load_tracks
from app.shared.db import connect_db


@pytest.mark.parametrize(
    ("actor_id", "owner_id"),
    [
        ("123456", ""),
        ("123456", None),
        ("", "123456"),
        (None, "123456"),
        ("999999", "123456"),
        ("@username", "123456"),
        ("123456", "not-numeric"),
        ("0", "0"),
    ],
)
def test_assert_telegram_owner_fails_closed(
    actor_id: str | None,
    owner_id: str | None,
) -> None:
    with pytest.raises(TelegramAuthError):
        assert_telegram_owner(actor_id, owner_id)


def test_assert_telegram_owner_accepts_exact_numeric_id() -> None:
    assert assert_telegram_owner(987654321, " 987654321 ") == "987654321"
    assert assert_telegram_owner("42", "42") == "42"


def test_parse_proposal_callback_valid_and_invalid() -> None:
    approved = parse_proposal_callback("opt:approve:prop_2026_01")
    assert approved.action == "approve"
    assert approved.proposal_id == "prop_2026_01"

    rejected = parse_proposal_callback("opt:reject:abc-1234")
    assert rejected.action == "reject"
    assert rejected.proposal_id == "abc-1234"

    for bad in ("", "opt:delete:1234", "opt:approve:bad/id", "other:approve:1234", "opt:approve:a"):
        with pytest.raises(ValueError):
            parse_proposal_callback(bad)


def test_find_pii_hits_and_save_master_facts_blocks_pii(tmp_path: Path) -> None:
    dirty = {
        "schema_version": 1,
        "summary_facts": [
            {
                "evidence_id": "EVIDENCE:SUM-1",
                "statement": "Contact me at candidate@example.org or +54 9 11 5555-1234",
                "tags": ["general"],
            }
        ],
    }
    hits = find_pii_hits(dirty)
    assert len(hits) == 2

    target = tmp_path / "master_facts.yaml"
    with pytest.raises(PiiViolationError):
        save_master_facts_yaml(dirty, target)
    assert not target.exists()


def test_save_master_facts_and_track_syncs_sqlite(tmp_path: Path) -> None:
    facts_path = tmp_path / "profiles" / "master_facts.yaml"
    tracks_dir = tmp_path / "profiles" / "tracks"
    db_path = tmp_path / "jobs.sqlite"

    facts_data = {
        "schema_version": 1,
        "summary_facts": [
            {
                "evidence_id": "EVIDENCE:SUM-1",
                "statement": "Built distributed APIs reducing p95 latency by 30%.",
                "tags": ["systems"],
            }
        ],
    }
    saved_facts = save_master_facts_yaml(facts_data, facts_path)
    assert saved_facts.all_evidence_ids() == {"EVIDENCE:SUM-1"}
    assert load_master_facts(facts_path) == saved_facts

    track_data = {
        "schema_version": 1,
        "track_id": "platform-ops",
        "display_name": "Platform & Reliability",
        "enabled": True,
        "target_roles": ["Site Reliability Engineer"],
        "required_keywords": ["linux"],
        "work_modes": ["remote"],
    }
    profile, track_path = save_track_profile_yaml(track_data, tracks_dir, db_path=db_path)
    assert track_path == tracks_dir / "platform-ops.yaml"
    assert profile.track_id == "platform-ops"
    assert "platform-ops" in load_tracks(tracks_dir)

    conn = connect_db(db_path)
    try:
        row = conn.execute(
            "SELECT track_id, display_name, enabled FROM tracks WHERE track_id = ?;",
            ("platform-ops",),
        ).fetchone()
        assert row is not None
        assert row["display_name"] == "Platform & Reliability"
        assert row["enabled"] == 1
    finally:
        conn.close()


def test_save_track_blocks_pii_and_save_config_blocks_fast_model(tmp_path: Path) -> None:
    tracks_dir = tmp_path / "tracks"
    dirty_track = {
        "schema_version": 1,
        "track_id": "ops-lead",
        "enabled": True,
        "form_answers": {
            "introduction": "Reach me at hidden.user@domain.test",
        },
    }
    with pytest.raises(PiiViolationError):
        save_track_profile_yaml(dirty_track, tracks_dir)
    assert not (tracks_dir / "ops-lead.yaml").exists()

    config_path = tmp_path / "config.yaml"
    bad_cfg = {
        "schema_version": 1,
        "hermes": {
            "models": {
                "scoring": "glm-5.3-fast",
            }
        },
    }
    with pytest.raises(ValidationError, match="Fast"):
        save_app_config_yaml(bad_cfg, config_path)
    assert not config_path.exists()

    good_cfg = {
        "schema_version": 1,
        "app": {"timezone": "UTC", "default_currency": "EUR", "default_locale": "en"},
        "hermes": {
            "provider": "hermes",
            "model_provider": "opencode-go",
            "models": {
                "extraction": "glm-5.3",
                "scoring": "glm-5.3",
                "tailoring": "kimi-k3.1-pro",
                "optimizer": "qwen3.8-max",
                "telegram_chat": "glm-5.3",
            },
        },
    }
    saved_cfg = save_app_config_yaml(good_cfg, config_path)
    assert saved_cfg.hermes.models.optimizer == "qwen3.8-max"
    assert load_app_config(config_path) == saved_cfg


def test_update_env_vars_whitelisted_atomic_and_chmod_600(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "# comment\nLLM_PROVIDER=hermes\nOPENCODE_GO_API_KEY=\n",
        encoding="utf-8",
    )

    updated = update_env_vars(
        env_path,
        {
            "OPENCODE_GO_API_KEY": "sk-test-key",
            "TELEGRAM_OWNER_USER_ID": "123456789",
            "CANDIDATE_FULL_NAME": "Ada Lovelace",
        },
    )
    assert updated == ["OPENCODE_GO_API_KEY", "TELEGRAM_OWNER_USER_ID", "CANDIDATE_FULL_NAME"]

    content = env_path.read_text(encoding="utf-8")
    assert "# comment" in content
    assert "LLM_PROVIDER=hermes" in content
    assert "OPENCODE_GO_API_KEY=sk-test-key" in content
    assert "TELEGRAM_OWNER_USER_ID=123456789" in content
    assert 'CANDIDATE_FULL_NAME="Ada Lovelace"' in content

    mode = stat.S_IMODE(env_path.stat().st_mode)
    assert mode == 0o600

    with pytest.raises(ValueError, match="Unsupported environment key"):
        update_env_vars(env_path, {"PATH": "/evil"})

    with pytest.raises(ValueError, match="multiline"):
        update_env_vars(env_path, {"CANDIDATE_EMAIL": "a@b.com\nEVIL=1"})
