from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import yaml

from app.hermes.cli import main as hermes_cli_main
from app.hermes.manifest import (
    CRON_SCRIPT_NAMES,
    PRODUCTION_SKILLS,
    SKILL_PREFIX,
    build_cron_manifest,
    build_telegram_gateway_config,
    inspect_setup_status,
    sync_scripts_to_hermes_home,
    sync_skills_to_hermes_home,
)
from app.shared.config import EnvSettings, PiiSettings, load_runtime_bundle
from app.shared.contracts import AppYamlConfig, HermesConfig, HermesModelsConfig

REPO_ROOT = Path(__file__).resolve().parents[3]
SKILLS_SRC = REPO_ROOT / "app" / "skills"


def test_all_production_skills_have_valid_yaml_frontmatter_and_no_forbidden_refs() -> None:
    for slug in PRODUCTION_SKILLS:
        skill_md = SKILLS_SRC / slug / "SKILL.md"
        assert skill_md.is_file(), f"Missing SKILL.md for {slug}"
        text = skill_md.read_text(encoding="utf-8")
        assert text.startswith("---\n"), f"{slug} SKILL.md missing YAML frontmatter"
        parts = text.split("---\n", 2)
        assert len(parts) == 3
        meta = yaml.safe_load(parts[1])
        assert meta["name"] == slug
        assert isinstance(meta["description"], str) and len(meta["description"]) >= 20
        assert "agy " not in text.lower()


def test_sync_skills_to_hermes_home_is_idempotent_in_symlink_and_copy_modes(
    tmp_path: Path,
) -> None:
    hermes_home = tmp_path / "hermes-home"
    first = sync_skills_to_hermes_home(SKILLS_SRC, hermes_home, mode="symlink")
    second = sync_skills_to_hermes_home(SKILLS_SRC, hermes_home, mode="symlink")
    assert len(first) == len(PRODUCTION_SKILLS)
    assert first == second
    for slug in PRODUCTION_SKILLS:
        installed = hermes_home / "skills" / f"{SKILL_PREFIX}{slug}"
        assert installed.is_symlink()
        assert (installed / "SKILL.md").is_file()

    copy_home = tmp_path / "hermes-copy"
    copied = sync_skills_to_hermes_home(SKILLS_SRC, copy_home, mode="copy")
    assert len(copied) == len(PRODUCTION_SKILLS)
    for slug in PRODUCTION_SKILLS:
        installed = copy_home / "skills" / f"{SKILL_PREFIX}{slug}"
        assert installed.is_dir() and not installed.is_symlink()
        assert (installed / "SKILL.md").is_file()


def test_cron_manifest_and_gateway_config_respect_dynamic_opencode_go_models(
    tmp_path: Path,
) -> None:
    cfg = AppYamlConfig(
        hermes=HermesConfig(
            provider="hermes",
            model_provider="opencode-go",
            models=HermesModelsConfig(
                extraction="glm-5.3",
                scoring="glm-5.3",
                tailoring="kimi-k3.1-pro",
                optimizer="qwen3.8-max",
                telegram_chat="glm-5.3",
            ),
        )
    )
    cfg_path = tmp_path / "data" / "config.yaml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(yaml.safe_dump(cfg.model_dump(mode="json")), encoding="utf-8")

    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=tmp_path / "data",
        JOBHUNTER_CONFIG_PATH=cfg_path,
        JOBHUNTER_DB_PATH=tmp_path / "data" / "jobs.sqlite",
        TELEGRAM_BOT_TOKEN="secret-bot-token",
        TELEGRAM_OWNER_USER_ID="123456789",
        OPENCODE_GO_API_KEY="secret-opengo-key",
    )
    bundle = load_runtime_bundle(env)
    manifest = build_cron_manifest(bundle, repo_root=REPO_ROOT)

    assert manifest["model_provider"] == "opencode-go"
    assert manifest["model_routing"]["tailoring"]["model"] == "kimi-k3.1-pro"
    assert manifest["model_routing"]["optimizer"]["model"] == "qwen3.8-max"
    assert manifest["model_routing"]["scoring"]["model"] == "glm-5.3"

    jobs_by_id = {job["id"]: job for job in manifest["jobs"]}
    assert jobs_by_id["job-hunter-ingest"]["mode"] == "no-agent"
    assert jobs_by_id["job-hunter-ingest"]["no_agent"] is True
    assert jobs_by_id["job-hunter-ingest"]["token_cost"] == 0
    assert jobs_by_id["job-hunter-ingest"]["script"] == "job-hunter-ingest.sh"
    assert "hermes cron create" in jobs_by_id["job-hunter-ingest"]["hermes_cli_command"]
    assert "--no-agent" in jobs_by_id["job-hunter-ingest"]["hermes_cli_command"]
    assert "--script job-hunter-ingest.sh" in jobs_by_id["job-hunter-ingest"]["hermes_cli_command"]
    assert jobs_by_id["job-hunter-career-optimizer"]["model"] == "qwen3.8-max"
    assert jobs_by_id["job-hunter-career-optimizer"]["skill"] == "job-hunter-career-optimizer"
    assert (
        "--skills job-hunter-career-optimizer"
        in (jobs_by_id["job-hunter-career-optimizer"]["hermes_cli_command"])
    )
    assert jobs_by_id["job-hunter-db-backup"]["mode"] == "no-agent"
    assert jobs_by_id["job-hunter-db-backup"]["no_agent"] is True
    assert jobs_by_id["job-hunter-db-backup"]["token_cost"] == 0
    assert jobs_by_id["job-hunter-db-backup"]["script"] == "job-hunter-db-backup.sh"
    assert "--no-agent" in jobs_by_id["job-hunter-db-backup"]["hermes_cli_command"]
    assert (
        "--script job-hunter-db-backup.sh"
        in jobs_by_id["job-hunter-db-backup"]["hermes_cli_command"]
    )

    serialized = json.dumps(manifest)
    assert "secret-bot-token" not in serialized
    assert "secret-opengo-key" not in serialized

    gateway = build_telegram_gateway_config(bundle)
    assert gateway["owner_configured"] is True
    assert gateway["env_contract"]["GATEWAY_ALLOW_ALL_USERS"] == "false"
    assert gateway["env_contract"]["TELEGRAM_ALLOWED_USERS"] == "${TELEGRAM_OWNER_USER_ID}"
    assert "secret-bot-token" not in json.dumps(gateway)


def test_inspect_setup_status_and_cli_subcommands(
    tmp_path: Path,
    capsys: object,
) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        f"JOBHUNTER_DATA_DIR={tmp_path / 'data'}\n"
        f"JOBHUNTER_CONFIG_PATH={tmp_path / 'data' / 'config.yaml'}\n"
        f"JOBHUNTER_DB_PATH={tmp_path / 'data' / 'jobs.sqlite'}\n"
        "OPENCODE_GO_API_KEY=\n"
        "TELEGRAM_BOT_TOKEN=\n"
        "TELEGRAM_OWNER_USER_ID=\n",
        encoding="utf-8",
    )
    env = EnvSettings(_env_file=env_path)
    pii = PiiSettings(_env_file=env_path)
    bundle = load_runtime_bundle(env)
    hermes_home = tmp_path / "hermes-home"

    status = inspect_setup_status(env, pii, bundle, repo_root=REPO_ROOT, hermes_home=hermes_home)
    assert status["missing_required_env"] == [
        "OPENCODE_GO_API_KEY",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_OWNER_USER_ID",
    ]
    assert status["tracks_count"] == 0
    assert status["next_step"] == "configure_missing_env"

    rc_sync = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "sync-skills",
            "--hermes-home",
            str(hermes_home),
        ]
    )
    assert rc_sync == 0
    for slug in PRODUCTION_SKILLS:
        assert (hermes_home / "skills" / f"{SKILL_PREFIX}{slug}" / "SKILL.md").is_file()
    for script_name in CRON_SCRIPT_NAMES:
        script_path = hermes_home / "scripts" / script_name
        assert script_path.is_file()
        assert os.access(script_path, os.X_OK)

    synced_scripts = sync_scripts_to_hermes_home(hermes_home, repo_root=REPO_ROOT)
    assert len(synced_scripts) == len(CRON_SCRIPT_NAMES)

    rc_cron = hermes_cli_main(["--env-file", str(env_path), "render-crons"])
    assert rc_cron == 0

    rc_check = hermes_cli_main(
        [
            "--env-file",
            str(env_path),
            "check-setup",
            "--hermes-home",
            str(hermes_home),
        ]
    )
    assert rc_check == 0


def test_bootstrap_hermes_script_is_idempotent_in_isolated_env(tmp_path: Path) -> None:
    script = REPO_ROOT / "scripts" / "bootstrap-hermes.sh"
    assert script.is_file()
    hermes_home = tmp_path / "hermes-home"
    data_dir = tmp_path / "data"
    env_path = tmp_path / ".env"
    env_path.write_text(
        f"JOBHUNTER_DATA_DIR={data_dir}\n"
        f"JOBHUNTER_CONFIG_PATH={data_dir / 'config.yaml'}\n"
        f"JOBHUNTER_DB_PATH={data_dir / 'jobs.sqlite'}\n"
        "LLM_PROVIDER=mock\n",
        encoding="utf-8",
    )

    child_env = {
        **os.environ,
        "HERMES_HOME": str(hermes_home),
        "JOBHUNTER_ENV_FILE": str(env_path),
    }
    for _ in range(2):
        res = subprocess.run(
            ["bash", str(script), "--skip-frontend-build"],
            cwd=REPO_ROOT,
            env=child_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, res.stderr

    assert (data_dir / "hermes" / "cron-manifest.json").is_file()
    assert (data_dir / "hermes" / "telegram-gateway.json").is_file()
    for slug in PRODUCTION_SKILLS:
        assert (hermes_home / "skills" / f"{SKILL_PREFIX}{slug}" / "SKILL.md").is_file()
    for script_name in CRON_SCRIPT_NAMES:
        assert (hermes_home / "scripts" / script_name).is_file()


def test_install_agent_guide_covers_one_prompt_flow_and_safety_rules() -> None:
    guide = REPO_ROOT / "INSTALL_AGENT.md"
    assert guide.is_file()
    text = guide.read_text(encoding="utf-8")
    for required_snippet in (
        "./scripts/init.sh",
        "./scripts/bootstrap-hermes.sh",
        "check-setup",
        "OPENCODE_GO_API_KEY",
        "TELEGRAM_OWNER_USER_ID",
        "GATEWAY_ALLOW_ALL_USERS=false",
        "job-hunter-profile-onboarding",
        "opencode-go",
        "docker compose up -d --build",
        "http://job-hunter:8000/health/scrapers?strict=true",
        "HEALTHCHECKS_PING_URL",
        "./scripts/backup-db.sh",
        "job-hunter-db-backup",
    ):
        assert required_snippet in text, f"INSTALL_AGENT.md missing {required_snippet!r}"

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for required_snippet in (
        "docker compose up -d --build",
        "Uptime Kuma",
        "Healthchecks.io",
        "./scripts/backup-db.sh",
    ):
        assert required_snippet in readme, f"README.md missing {required_snippet!r}"

    bootstrap_text = (REPO_ROOT / "scripts" / "bootstrap-hermes.sh").read_text(encoding="utf-8")
    assert "--docker" in bootstrap_text
    assert "docker compose" in bootstrap_text
