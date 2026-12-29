from __future__ import annotations

import json
import os
import shlex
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
    probe_configured_models,
    sync_scripts_to_hermes_home,
    sync_skills_to_hermes_home,
)
from app.shared.config import EnvSettings, PiiSettings, load_runtime_bundle
from app.shared.contracts import AppYamlConfig, HermesConfig, HermesModelsConfig, TrackProfile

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


def test_sync_skills_to_hermes_home_defaults_to_copy_and_is_idempotent(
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

    # Default mode must be copy and replace pre-existing symlinks so Path.rglob discovers SKILL.md
    replaced = sync_skills_to_hermes_home(SKILLS_SRC, hermes_home)
    assert len(replaced) == len(PRODUCTION_SKILLS)
    discovered = {p.parent.name for p in (hermes_home / "skills").rglob("SKILL.md")}
    for slug in PRODUCTION_SKILLS:
        name = f"{SKILL_PREFIX}{slug}"
        installed = hermes_home / "skills" / name
        assert installed.is_dir() and not installed.is_symlink()
        assert (installed / "SKILL.md").is_file()
        assert name in discovered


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
                optimizer="kimi-k3",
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
    assert manifest["model_routing"]["optimizer"]["model"] == "kimi-k3"
    assert manifest["model_routing"]["scoring"]["model"] == "glm-5.3"

    jobs_by_id = {job["id"]: job for job in manifest["jobs"]}
    for job in manifest["jobs"]:
        argv = shlex.split(job["hermes_cli_command"])
        assert argv[:3] == ["hermes", "cron", "create"]
        assert argv[3] == job["schedule"]
        assert "--schedule" not in argv
        assert "--prompt" not in argv
        assert "--skills" not in argv

    ingest_argv = shlex.split(jobs_by_id["job-hunter-ingest"]["hermes_cli_command"])
    assert jobs_by_id["job-hunter-ingest"]["mode"] == "no-agent"
    assert jobs_by_id["job-hunter-ingest"]["no_agent"] is True
    assert jobs_by_id["job-hunter-ingest"]["token_cost"] == 0
    assert jobs_by_id["job-hunter-ingest"]["script"] == "job-hunter-ingest.sh"
    assert "--no-agent" in ingest_argv
    assert "--script" in ingest_argv
    assert ingest_argv[ingest_argv.index("--script") + 1] == "job-hunter-ingest.sh"

    digest_argv = shlex.split(jobs_by_id["job-hunter-daily-digest"]["hermes_cli_command"])
    assert digest_argv[4] == jobs_by_id["job-hunter-daily-digest"]["prompt"]
    assert digest_argv[digest_argv.index("--provider") + 1] == "opencode-go"
    assert digest_argv[digest_argv.index("--model") + 1] == "glm-5.3"
    assert digest_argv[digest_argv.index("--deliver") + 1] == "telegram"

    opt_job = jobs_by_id["job-hunter-career-optimizer"]
    opt_argv = shlex.split(opt_job["hermes_cli_command"])
    assert opt_job["model"] == "kimi-k3"
    assert opt_job["skill"] == "job-hunter-career-optimizer"
    assert opt_argv[4] == opt_job["prompt"]
    assert "--skill" in opt_argv
    assert opt_argv[opt_argv.index("--skill") + 1] == "job-hunter-career-optimizer"
    assert opt_argv[opt_argv.index("--model") + 1] == "kimi-k3"

    backup_argv = shlex.split(jobs_by_id["job-hunter-db-backup"]["hermes_cli_command"])
    assert jobs_by_id["job-hunter-db-backup"]["mode"] == "no-agent"
    assert jobs_by_id["job-hunter-db-backup"]["no_agent"] is True
    assert jobs_by_id["job-hunter-db-backup"]["token_cost"] == 0
    assert jobs_by_id["job-hunter-db-backup"]["script"] == "job-hunter-db-backup.sh"
    assert "--no-agent" in backup_argv
    assert backup_argv[backup_argv.index("--script") + 1] == "job-hunter-db-backup.sh"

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
    # TELEGRAM_BOT_TOKEN lives in ~/.hermes/.env (Hermes gateway) and is NOT required here.
    assert status["missing_required_env"] == [
        "OPENCODE_GO_API_KEY",
        "TELEGRAM_OWNER_USER_ID",
    ]
    assert status["tracks_count"] == 0
    assert status["next_step"] == "configure_missing_env"

    # With OPENCODE_GO_API_KEY + TELEGRAM_OWNER_USER_ID set (and TELEGRAM_BOT_TOKEN empty),
    # env check passes and next_step advances to sync_hermes_skills.
    configured_env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=tmp_path / "data",
        JOBHUNTER_CONFIG_PATH=tmp_path / "data" / "config.yaml",
        JOBHUNTER_DB_PATH=tmp_path / "data" / "jobs.sqlite",
        OPENCODE_GO_API_KEY="sk-live-test",
        TELEGRAM_BOT_TOKEN="",
        TELEGRAM_OWNER_USER_ID="123456789",
    )
    configured_bundle = load_runtime_bundle(configured_env)
    status_no_bot_token = inspect_setup_status(
        configured_env,
        pii,
        configured_bundle,
        repo_root=REPO_ROOT,
        hermes_home=hermes_home,
    )
    assert status_no_bot_token["missing_required_env"] == []
    assert status_no_bot_token["next_step"] == "sync_hermes_skills"

    # Symlinked skills are invisible to Hermes' Path.rglob("SKILL.md") and must be flagged.
    sync_skills_to_hermes_home(SKILLS_SRC, hermes_home, mode="symlink")
    sync_scripts_to_hermes_home(hermes_home, repo_root=REPO_ROOT)
    status_symlink = inspect_setup_status(
        configured_env,
        pii,
        configured_bundle,
        repo_root=REPO_ROOT,
        hermes_home=hermes_home,
    )
    assert status_symlink["skills_installed"] == []
    assert len(status_symlink["skills_missing"]) == len(PRODUCTION_SKILLS)
    assert status_symlink["skills_symlink_invisible"] == status_symlink["skills_missing"]
    assert status_symlink["next_step"] == "sync_hermes_skills"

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
        skill_dir = hermes_home / "skills" / f"{SKILL_PREFIX}{slug}"
        assert skill_dir.is_dir() and not skill_dir.is_symlink()
        assert (skill_dir / "SKILL.md").is_file()
    for script_name in CRON_SCRIPT_NAMES:
        script_path = hermes_home / "scripts" / script_name
        assert script_path.is_file()
        assert os.access(script_path, os.X_OK)

    status_copied = inspect_setup_status(
        configured_env,
        pii,
        configured_bundle,
        repo_root=REPO_ROOT,
        hermes_home=hermes_home,
    )
    assert len(status_copied["skills_installed"]) == len(PRODUCTION_SKILLS)
    assert status_copied["skills_missing"] == []
    assert status_copied["skills_symlink_invisible"] == []
    assert status_copied["next_step"] in {"build_frontend", "run_telegram_onboarding"}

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


def test_probe_configured_models_and_anthropic_extra_hint(tmp_path: Path) -> None:
    cfg_path = tmp_path / "data" / "config.yaml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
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
    cfg_path.write_text(yaml.safe_dump(cfg.model_dump(mode="json")), encoding="utf-8")

    env = EnvSettings(
        _env_file=None,
        JOBHUNTER_DATA_DIR=tmp_path / "data",
        JOBHUNTER_CONFIG_PATH=cfg_path,
        JOBHUNTER_DB_PATH=tmp_path / "data" / "jobs.sqlite",
        LLM_PROVIDER="hermes",
        OPENCODE_GO_API_KEY="sk-probe-test",
        TELEGRAM_OWNER_USER_ID="123456789",
    )
    pii = PiiSettings(_env_file=None)
    bundle = load_runtime_bundle(env)
    hermes_home = tmp_path / "hermes-home"
    sync_skills_to_hermes_home(SKILLS_SRC, hermes_home)
    sync_scripts_to_hermes_home(hermes_home, repo_root=REPO_ROOT)

    probed_models: list[str] = []

    def fake_runner(
        argv: list[str],
        *,
        env: dict[str, str],
        timeout: int,
        capture_output: bool,
        text: bool,
        check: bool,
    ) -> subprocess.CompletedProcess[str]:
        model_id = argv[argv.index("--model") + 1]
        probed_models.append(model_id)
        if model_id == "qwen3.8-max":
            return subprocess.CompletedProcess(
                args=argv,
                returncode=1,
                stdout="",
                stderr="ImportError: The 'anthropic' package is required",
            )
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout="OK\n", stderr="")

    preflight = probe_configured_models(env, bundle, runner=fake_runner)
    assert probed_models == ["glm-5.3", "kimi-k3.1-pro", "qwen3.8-max"]
    assert preflight["all_ok"] is False
    by_model = {item["model"]: item for item in preflight["results"]}
    assert by_model["glm-5.3"]["ok"] is True
    assert by_model["kimi-k3.1-pro"]["ok"] is True
    assert by_model["qwen3.8-max"]["ok"] is False
    assert "anthropic" in by_model["qwen3.8-max"]["hint"]

    status = inspect_setup_status(
        env,
        pii,
        bundle,
        repo_root=REPO_ROOT,
        hermes_home=hermes_home,
        probe_models=True,
        runner=fake_runner,
    )
    assert status["models_requiring_anthropic_extra"] == ["qwen3.8-max"]
    assert status["next_step"] == "fix_hermes_models"
    assert status["model_preflight"]["all_ok"] is False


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
    discovered = {p.parent.name for p in (hermes_home / "skills").rglob("SKILL.md")}
    for slug in PRODUCTION_SKILLS:
        skill_dir = hermes_home / "skills" / f"{SKILL_PREFIX}{slug}"
        assert skill_dir.is_dir() and not skill_dir.is_symlink()
        assert (skill_dir / "SKILL.md").is_file()
        assert f"{SKILL_PREFIX}{slug}" in discovered
    for script_name in CRON_SCRIPT_NAMES:
        assert (hermes_home / "scripts" / script_name).is_file()


def test_install_agent_guide_covers_one_prompt_flow_and_safety_rules() -> None:
    guide = REPO_ROOT / "INSTALL_AGENT.md"
    assert guide.is_file()
    text = guide.read_text(encoding="utf-8")
    assert "0.21.6" not in text
    for required_snippet in (
        "./scripts/init.sh",
        "./scripts/bootstrap-hermes.sh",
        "check-setup",
        "--probe-models",
        'hermes chat --provider opencode-go -m glm-5.3 --quiet -q "Responde solo: OK"',
        "OPENCODE_GO_API_KEY",
        "TELEGRAM_OWNER_USER_ID",
        "GATEWAY_ALLOW_ALL_USERS=false",
        "job-hunter-profile-onboarding",
        "opencode-go",
        "kimi-k3",
        "anthropic",
        "docker compose up -d --build",
        "http://job-hunter:8000/health/scrapers?strict=true",
        "HEALTHCHECKS_PING_URL",
        "./scripts/backup-db.sh",
        "job-hunter-db-backup",
        "linkedin_guest",
        "Palabras y Pesos",
    ):
        assert required_snippet in text, f"INSTALL_AGENT.md missing {required_snippet!r}"
    assert "solo lectura IMAP" not in text

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for required_snippet in (
        "docker compose up -d --build",
        "Uptime Kuma",
        "Healthchecks.io",
        "./scripts/backup-db.sh",
        "computrabajo",
        "indeed_cffi",
        "linkedin_guest",
        "Palabras y Pesos",
        "recalculate-scores",
    ):
        assert required_snippet in readme, f"README.md missing {required_snippet!r}"

    bootstrap_text = (REPO_ROOT / "scripts" / "bootstrap-hermes.sh").read_text(encoding="utf-8")
    assert "--docker" in bootstrap_text
    assert "docker compose" in bootstrap_text


def test_example_templates_cover_hybrid_ingestors_and_weighted_scoring() -> None:
    config_path = REPO_ROOT / "app" / "examples" / "config.yaml.example"
    raw_config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    cfg = AppYamlConfig.model_validate(raw_config)

    ingestors_by_type = {ing.type: ing for ing in cfg.ingestors}
    for required_type in ("computrabajo", "indeed_cffi", "linkedin_guest", "aeok"):
        assert required_type in ingestors_by_type, (
            f"config.yaml.example missing ingestor type {required_type!r}"
        )
        assert ingestors_by_type[required_type].enabled is False
    assert all(not ing.enabled for ing in cfg.ingestors)
    config_text = config_path.read_text(encoding="utf-8").lower()
    assert "ar.computrabajo.com" not in config_text
    assert "ar.indeed.com" not in config_text

    track_path = (
        REPO_ROOT / "app" / "examples" / "profiles" / "tracks" / "example-track.yaml.example"
    )
    raw_track = yaml.safe_load(track_path.read_text(encoding="utf-8"))
    assert "search_queries" in raw_track
    assert "lexical_scoring" in raw_track
    assert "keyword_weights" in raw_track["lexical_scoring"]

    track = TrackProfile.model_validate(raw_track)
    assert track.enabled is False
    assert track.search_queries == []
    assert track.lexical_scoring.keyword_weights == {}
    assert track.lexical_scoring.required_keywords_mode == "any"


def test_skills_reflect_hybrid_search_engine_and_unified_weights() -> None:
    onboarding = (SKILLS_SRC / "profile-onboarding" / "SKILL.md").read_text(encoding="utf-8")
    for snippet in (
        "computrabajo",
        "indeed_cffi",
        "linkedin_guest",
        "aeok",
        "search_queries",
        "keyword_weights",
        "enforce_locations",
        "required_keywords_mode",
    ):
        assert snippet in onboarding, f"profile-onboarding SKILL.md missing {snippet!r}"
    assert "únicamente alertas por correo mediante el conector `imap_eml`" not in onboarding

    ats_scorer = (SKILLS_SRC / "ats-scorer" / "SKILL.md").read_text(encoding="utf-8")
    for snippet in ("lexical_scoring", "keyword_weights", "dealbreakers"):
        assert snippet in ats_scorer, f"ats-scorer SKILL.md missing {snippet!r}"

    optimizer = (SKILLS_SRC / "career-optimizer" / "SKILL.md").read_text(encoding="utf-8")
    for snippet in ("search_queries", "keyword_weights", "lexical_scoring"):
        assert snippet in optimizer, f"career-optimizer SKILL.md missing {snippet!r}"


def test_task8_user_yaml_example_and_unified_skills_v1_v2() -> None:
    from app.shared.contracts import UserProfile

    # user.yaml.example exists, validates strictly against UserProfile, and has no real PII/names
    user_example_path = REPO_ROOT / "app" / "examples" / "profiles" / "user.yaml.example"
    assert user_example_path.is_file(), "Missing app/examples/profiles/user.yaml.example"
    raw_user = yaml.safe_load(user_example_path.read_text(encoding="utf-8"))
    user_profile = UserProfile.model_validate(raw_user)
    assert user_profile.default_max_active_days >= 1

    # example-track.yaml.example reflects Phase 7 fields
    track_path = (
        REPO_ROOT / "app" / "examples" / "profiles" / "tracks" / "example-track.yaml.example"
    )
    raw_track = yaml.safe_load(track_path.read_text(encoding="utf-8"))
    assert "is_default" in raw_track
    assert "cv_enabled" in raw_track
    assert "experience_level" in raw_track
    assert "max_years_experience" in raw_track["lexical_scoring"]
    assert "enforce_max_active_days" in raw_track["lexical_scoring"]
    assert "apply_experience_filter_by_source" in raw_track["lexical_scoring"]
    TrackProfile.model_validate(raw_track)

    # job-hunter-ops skill exists with valid frontmatter and safe v1 protocol
    ops_path = SKILLS_SRC / "job-hunter-ops" / "SKILL.md"
    assert ops_path.is_file(), "Missing app/skills/job-hunter-ops/SKILL.md"
    ops_text = ops_path.read_text(encoding="utf-8")
    assert ops_text.startswith("---\n")
    parts = ops_text.split("---\n", 2)
    assert len(parts) == 3
    ops_meta = yaml.safe_load(parts[1])
    assert ops_meta["name"] == "job-hunter-ops"
    assert isinstance(ops_meta["description"], str) and len(ops_meta["description"]) >= 20
    assert "agy " not in ops_text.lower()
    for snippet in (
        "top",
        "stats",
        "ingest",
        "apply",
        "reject",
        "clean",
        "--user",
        "link",
        "SQL",
        "confirmación",
    ):
        assert snippet.lower() in ops_text.lower(), f"job-hunter-ops SKILL.md missing {snippet!r}"
    # Privacy: no hardcoded personal names in versioned skill
    for forbidden_name in ("sebastián", "sebastian", "carlos", "carlitos"):
        assert forbidden_name not in ops_text.lower(), (
            f"job-hunter-ops SKILL.md must not hardcode real name {forbidden_name!r}"
        )

    # profile-onboarding covers multi-user YAML interview in 3-4 rounds and cv_enabled
    onboarding = (SKILLS_SRC / "profile-onboarding" / "SKILL.md").read_text(encoding="utf-8")
    for snippet in ("data/users/", "user create", "cv_enabled", "experience_level", "--user"):
        assert snippet in onboarding, f"profile-onboarding SKILL.md missing {snippet!r}"

    # ats-scorer is optional / on-demand (not mandatory for daily ranking)
    ats_scorer = (SKILLS_SRC / "ats-scorer" / "SKILL.md").read_text(encoding="utf-8")
    assert "opcional" in ats_scorer.lower() or "bajo demanda" in ats_scorer.lower()

    # career-optimizer aligned with --user, max_active_days, experience_level
    optimizer = (SKILLS_SRC / "career-optimizer" / "SKILL.md").read_text(encoding="utf-8")
    for snippet in ("--user", "max_active_days", "experience_level"):
        assert snippet in optimizer, f"career-optimizer SKILL.md missing {snippet!r}"

    # skills README documents job-hunter-ops and YAML multi-user layout
    skills_readme = (SKILLS_SRC / "README.md").read_text(encoding="utf-8")
    assert "job-hunter-ops" in skills_readme
    assert "data/users/" in skills_readme


def test_check_setup_uses_multi_user_facts_and_prefixed_pii(
    tmp_path: Path,
    capsys: object,
) -> None:
    from app.hermes.cli import main as cli_main

    data_dir = tmp_path / "data"
    user_dir = data_dir / "users" / "user-a"
    (user_dir / "tracks").mkdir(parents=True)
    (data_dir / "config.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    (user_dir / "user.yaml").write_text(
        "schema_version: 1\nuser_id: user-a\ndisplay_name: User A\n",
        encoding="utf-8",
    )
    (user_dir / "master_facts.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    env_path = tmp_path / ".env"
    env_path.write_text(
        f"JOBHUNTER_DATA_DIR={data_dir}\n"
        f"JOBHUNTER_CONFIG_PATH={data_dir / 'config.yaml'}\n"
        f"JOBHUNTER_DB_PATH={data_dir / 'jobs.sqlite'}\n"
        "OPENCODE_GO_API_KEY=sk-test\n"
        "TELEGRAM_OWNER_USER_ID=123456\n"
        "USER_USER_A_CANDIDATE_FULL_NAME=Alice Test\n"
        "USER_USER_A_CANDIDATE_EMAIL=alice@example.org\n",
        encoding="utf-8",
    )
    rc = cli_main(
        [
            "--env-file",
            str(env_path),
            "check-setup",
            "--user",
            "user-a",
            "--hermes-home",
            str(tmp_path / "hermes-home"),
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)  # type: ignore[union-attr]
    assert payload["master_facts_exists"] is True
    assert "CANDIDATE_FULL_NAME" not in payload["missing_optional_pii_env"]
    assert "CANDIDATE_EMAIL" not in payload["missing_optional_pii_env"]
    assert "CANDIDATE_PHONE" in payload["missing_optional_pii_env"]
