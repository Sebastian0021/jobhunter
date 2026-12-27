from pathlib import Path

import pytest

from app.shared.config import (
    EnvSettings,
    PiiSettings,
    load_app_config,
    load_master_facts,
    load_runtime_bundle,
    load_tracks,
)

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


def test_load_app_config_and_master_facts_from_fixtures() -> None:
    cfg = load_app_config(FIXTURES_DIR / "config.yaml")
    facts = load_master_facts(FIXTURES_DIR / "profiles" / "master_facts.yaml")

    assert cfg.hermes.provider == "mock"
    assert cfg.hermes.model_provider == "opencode-go"
    assert cfg.scheduler.excluded_utc_windows == []
    assert len(facts.all_evidence_ids()) >= 4


def test_load_tracks_handles_heterogeneous_profiles_without_mixing() -> None:
    tracks = load_tracks(FIXTURES_DIR / "profiles" / "tracks")
    assert set(tracks.keys()) == {"backend-systems", "hospitality-frontdesk"}

    tech = tracks["backend-systems"]
    hosp = tracks["hospitality-frontdesk"]
    assert tech.cv_settings.locale != hosp.cv_settings.locale
    assert tech.salary_expectation.currency != hosp.salary_expectation.currency
    assert set(tech.required_keywords).isdisjoint(set(hosp.required_keywords))


def test_load_tracks_supports_arbitrary_n_user_created_tracks(tmp_path: Path) -> None:
    for slug in ("audio-editing", "logistics-ops", "qa-automation"):
        (tmp_path / f"{slug}.yaml").write_text(
            f'schema_version: 1\ntrack_id: "{slug}"\ndisplay_name: "{slug}"\nenabled: true\n',
            encoding="utf-8",
        )
    tracks = load_tracks(tmp_path)
    assert list(tracks.keys()) == ["audio-editing", "logistics-ops", "qa-automation"]


def test_load_tracks_rejects_filename_track_id_mismatch(tmp_path: Path) -> None:
    bad_file = tmp_path / "wrong-name.yaml"
    bad_file.write_text(
        'schema_version: 1\ntrack_id: "other-slug"\ndisplay_name: "Mismatch"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="wrong-name.yaml"):
        load_tracks(tmp_path)


def test_load_tracks_empty_or_missing_directory_returns_empty_dict(tmp_path: Path) -> None:
    assert load_tracks(tmp_path) == {}
    assert load_tracks(tmp_path / "not-created-yet") == {}


def test_load_tracks_enabled_only_filter(tmp_path: Path) -> None:
    (tmp_path / "active-track.yaml").write_text(
        'schema_version: 1\ntrack_id: "active-track"\nenabled: true\n',
        encoding="utf-8",
    )
    (tmp_path / "paused-track.yaml").write_text(
        'schema_version: 1\ntrack_id: "paused-track"\nenabled: false\n',
        encoding="utf-8",
    )
    enabled = load_tracks(tmp_path, enabled_only=True)
    assert list(enabled.keys()) == ["active-track"]


def test_pii_is_isolated_from_env_settings_and_formats_cli_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CANDIDATE_FULL_NAME", "Alex Example")
    monkeypatch.setenv("CANDIDATE_EMAIL", "alex@example.test")
    monkeypatch.setenv("CANDIDATE_PHONE", "+1-555-0199")
    monkeypatch.setenv("LLM_PROVIDER", "mock")

    env = EnvSettings(_env_file=None)
    pii = PiiSettings(_env_file=None)

    assert env.llm_provider == "mock"
    assert "alex@example.test" not in env.model_dump_json()
    assert "+1-555-0199" not in env.model_dump_json()

    cli_args = pii.to_rendercv_cli_args()
    assert "--cv.name" in cli_args
    assert "--cv.email" in cli_args
    assert "--cv.phone" in cli_args


def test_load_runtime_bundle_contains_no_pii_and_respects_env(tmp_path: Path) -> None:
    config_copy = tmp_path / "config.yaml"
    tracks_dir = tmp_path / "tracks"
    tracks_dir.mkdir()
    facts_path = tmp_path / "master_facts.yaml"
    facts_path.write_text("schema_version: 1\n", encoding="utf-8")
    config_copy.write_text(
        f"schema_version: 1\n"
        f"app:\n"
        f'  data_dir: "{tmp_path}"\n'
        f'  tracks_dir: "{tracks_dir}"\n'
        f'  master_facts_path: "{facts_path}"\n',
        encoding="utf-8",
    )

    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=tmp_path,
        JOBHUNTER_CONFIG_PATH=config_copy,
        JOBHUNTER_DB_PATH=tmp_path / "jobs.sqlite",
        LLM_PROVIDER="mock",
    )
    bundle = load_runtime_bundle(env)
    assert bundle.tracks == {}
    assert bundle.master_facts.all_evidence_ids() == set()
    assert bundle.config.schema_version == 1


def test_example_templates_pass_real_loaders() -> None:
    app_root = Path(__file__).resolve().parents[2]
    cfg = load_app_config(app_root / "examples" / "config.yaml.example")
    facts = load_master_facts(app_root / "examples" / "profiles" / "master_facts.yaml.example")
    assert cfg.schema_version == 1
    assert facts.schema_version == 1
