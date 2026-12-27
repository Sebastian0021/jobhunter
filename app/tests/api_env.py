"""Shared builders for isolated FastAPI test environments (fictional data, zero PII)."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import yaml

from app.backend.pipeline import sync_tracks_to_db
from app.shared.config import EnvSettings, load_runtime_bundle
from app.shared.db import init_db

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def build_api_test_env(
    tmp_path: Path,
    *,
    ingestors: list[dict[str, Any]] | None = None,
    with_profiles: bool = True,
) -> EnvSettings:
    """Create data/ with config.yaml (+ optional fixture profiles) and synced SQLite tracks."""
    data_dir = tmp_path / "data"
    profiles_dir = data_dir / "profiles"
    tracks_dir = profiles_dir / "tracks"
    tracks_dir.mkdir(parents=True, exist_ok=True)

    if with_profiles:
        shutil.copy2(
            FIXTURES_DIR / "profiles" / "master_facts.yaml",
            profiles_dir / "master_facts.yaml",
        )
        for track_yaml in (FIXTURES_DIR / "profiles" / "tracks").glob("*.yaml"):
            shutil.copy2(track_yaml, tracks_dir / track_yaml.name)

    config_path = data_dir / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "app": {
                    "data_dir": str(data_dir),
                    "tracks_dir": str(tracks_dir),
                    "master_facts_path": str(profiles_dir / "master_facts.yaml"),
                },
                "hermes": {"provider": "mock"},
                "ingestors": ingestors or [],
            }
        ),
        encoding="utf-8",
    )
    env = EnvSettings(
        _env_file=None,
        jobhunter_data_dir=data_dir,
        jobhunter_config_path=config_path,
        jobhunter_db_path=data_dir / "jobs.sqlite",
        llm_provider="mock",
    )
    conn = init_db(env.jobhunter_db_path)
    try:
        sync_tracks_to_db(conn, load_runtime_bundle(env).tracks)
    finally:
        conn.close()
    return env
