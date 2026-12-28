"""Hermes Agent skill sync, opencode-go cron manifests, Telegram gateway config, and setup check."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, Literal

from app.backend.llm.hermes_client import (
    HermesClient,
    SubprocessRunner,
    build_sanitized_subprocess_env,
)
from app.hermes.guard import NUMERIC_TELEGRAM_ID_RE
from app.hermes.profiles import atomic_write_text
from app.shared.config import EnvSettings, PiiSettings, RuntimeBundle
from app.shared.contracts import ModelTaskRole

PRODUCTION_SKILLS: tuple[str, ...] = (
    "profile-onboarding",
    "ats-scorer",
    "cv-tailor-rendercv",
    "career-optimizer",
)
CRON_SCRIPT_NAMES: tuple[str, ...] = (
    "job-hunter-ingest.sh",
    "job-hunter-db-backup.sh",
)
ANTHROPIC_EXTRA_MODELS: frozenset[str] = frozenset({"qwen3.8-max", "minimax-m3"})
SKILL_PREFIX = "job-hunter-"
DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SKILLS_SRC = DEFAULT_REPO_ROOT / "app" / "skills"


def sync_scripts_to_hermes_home(
    hermes_home: Path,
    *,
    repo_root: Path = DEFAULT_REPO_ROOT,
) -> list[Path]:
    """Idempotently install zero-token wrapper scripts into <hermes_home>/scripts/."""
    resolved_root = repo_root.resolve()
    python_bin = resolved_root / ".venv" / "bin" / "python"
    scripts_dir = hermes_home / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)

    definitions: tuple[tuple[str, list[str]], ...] = (
        (
            "job-hunter-ingest.sh",
            [str(python_bin), "-m", "app.hermes.cli", "ingest", "--respect-quiet-hours"],
        ),
        (
            "job-hunter-db-backup.sh",
            [str(python_bin), "-m", "app.hermes.cli", "backup-db"],
        ),
    )

    installed: list[Path] = []
    for filename, cmd in definitions:
        script_path = scripts_dir / filename
        body = (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            f"cd {shlex.quote(str(resolved_root))}\n"
            f'exec {shlex.join(cmd)} "$@"\n'
        )
        atomic_write_text(script_path, body, mode=0o755)
        installed.append(script_path)
    return installed


def sync_skills_to_hermes_home(
    skills_src: Path,
    hermes_home: Path,
    *,
    mode: Literal["copy", "symlink"] = "copy",
) -> list[Path]:
    """Idempotently register all job-hunter production skills in <hermes_home>/skills/.

    Defaults to ``copy`` because Hermes discovers skills with ``Path.rglob('SKILL.md')``
    which does not descend into symlinked skill directories.
    """
    target_root = hermes_home / "skills"
    target_root.mkdir(parents=True, exist_ok=True)
    installed: list[Path] = []

    for slug in PRODUCTION_SKILLS:
        source_dir = (skills_src / slug).resolve()
        if not (source_dir / "SKILL.md").is_file():
            msg = f"Production skill missing SKILL.md: {source_dir}"
            raise FileNotFoundError(msg)

        dest = target_root / f"{SKILL_PREFIX}{slug}"
        if mode == "symlink":
            if dest.is_symlink() or dest.is_file():
                dest.unlink()
            elif dest.is_dir():
                shutil.rmtree(dest)
            os.symlink(source_dir, dest)
        else:
            if dest.is_symlink() or dest.is_file():
                dest.unlink()
            shutil.copytree(source_dir, dest, dirs_exist_ok=True)
        installed.append(dest)

    return installed


def build_cron_manifest(
    bundle: RuntimeBundle,
    *,
    repo_root: Path = DEFAULT_REPO_ROOT,
    dashboard_url: str = "http://localhost:8000",
    ingest_schedule: str = "0 */4 * * *",
    digest_schedule: str = "0 8 * * *",
    optimizer_schedule: str = "0 10 * * 0",
    backup_schedule: str = "30 3 * * *",
) -> dict[str, Any]:
    """Generate dynamic Hermes cron recipes reading model routing from data/config.yaml."""
    resolved_root = repo_root.resolve()
    python_bin = str(resolved_root / ".venv" / "bin" / "python")
    provider = bundle.config.hermes.model_provider
    models = bundle.config.hermes.models

    model_routing = {
        role.value: {"provider": provider, "model": models.for_role(role)} for role in ModelTaskRole
    }

    ingest_cmd = [
        python_bin,
        "-m",
        "app.hermes.cli",
        "ingest",
        "--respect-quiet-hours",
    ]
    digest_cmd = [
        python_bin,
        "-m",
        "app.hermes.cli",
        "digest",
        "--dashboard-url",
        dashboard_url,
        "--format",
        "telegram",
        "--respect-quiet-hours",
    ]
    optimizer_cmd = [
        python_bin,
        "-m",
        "app.hermes.cli",
        "optimizer-run",
        "--respect-quiet-hours",
    ]
    backup_cmd = [
        python_bin,
        "-m",
        "app.hermes.cli",
        "backup-db",
    ]

    ingest_script = "job-hunter-ingest.sh"
    backup_script = "job-hunter-db-backup.sh"
    digest_prompt = (
        f"Run `{shlex.join(digest_cmd)}` inside `{resolved_root}` and deliver the resulting "
        "PII-free daily job digest to the Telegram owner."
    )
    optimizer_prompt = (
        f"Run `{shlex.join(optimizer_cmd)}` inside `{resolved_root}` using the "
        "`job-hunter-career-optimizer` skill, present the summary to the Telegram owner, "
        "and attach inline approve/reject buttons for every proposal."
    )

    jobs = [
        {
            "id": "job-hunter-ingest",
            "name": "job-hunter-ingest",
            "description": (
                "Zero-token scheduled ingestion and $0 prefiltering across enabled portals."
            ),
            "mode": "no-agent",
            "no_agent": True,
            "token_cost": 0,
            "schedule": ingest_schedule,
            "deliver": "telegram",
            "script": ingest_script,
            "workdir": str(resolved_root),
            "command": ingest_cmd,
            "hermes_cli_command": (
                f"hermes cron create {shlex.quote(ingest_schedule)} "
                f"--name job-hunter-ingest --no-agent "
                f"--script {shlex.quote(ingest_script)} "
                f"--deliver telegram"
            ),
        },
        {
            "id": "job-hunter-daily-digest",
            "name": "job-hunter-daily-digest",
            "description": (
                "Score pending matches (scoring model) and deliver multi-profile digest."
            ),
            "mode": "agent",
            "no_agent": False,
            "provider": provider,
            "model": models.scoring,
            "telegram_model": models.telegram_chat,
            "skills": [],
            "schedule": digest_schedule,
            "deliver": "telegram",
            "workdir": str(resolved_root),
            "command": digest_cmd,
            "prompt": digest_prompt,
            "hermes_cli_command": (
                f"hermes cron create {shlex.quote(digest_schedule)} "
                f"{shlex.quote(digest_prompt)} "
                f"--name job-hunter-daily-digest "
                f"--provider {shlex.quote(provider)} "
                f"--model {shlex.quote(models.telegram_chat)} "
                f"--deliver telegram"
            ),
        },
        {
            "id": "job-hunter-career-optimizer",
            "name": "job-hunter-career-optimizer",
            "description": "Weekly Career Optimizer report with owner-verified inline buttons.",
            "mode": "agent",
            "no_agent": False,
            "provider": provider,
            "model": models.optimizer,
            "skill": f"{SKILL_PREFIX}career-optimizer",
            "skills": [f"{SKILL_PREFIX}career-optimizer"],
            "schedule": optimizer_schedule,
            "deliver": "telegram",
            "workdir": str(resolved_root),
            "command": optimizer_cmd,
            "prompt": optimizer_prompt,
            "hermes_cli_command": (
                f"hermes cron create {shlex.quote(optimizer_schedule)} "
                f"{shlex.quote(optimizer_prompt)} "
                f"--name job-hunter-career-optimizer "
                f"--provider {shlex.quote(provider)} "
                f"--model {shlex.quote(models.optimizer)} "
                f"--skill {shlex.quote(f'{SKILL_PREFIX}career-optimizer')} "
                f"--deliver telegram"
            ),
        },
        {
            "id": "job-hunter-db-backup",
            "name": "job-hunter-db-backup",
            "description": (
                "Zero-token daily online SQLite WAL backup with integrity check and rotation."
            ),
            "mode": "no-agent",
            "no_agent": True,
            "token_cost": 0,
            "schedule": backup_schedule,
            "deliver": "local",
            "script": backup_script,
            "workdir": str(resolved_root),
            "command": backup_cmd,
            "hermes_cli_command": (
                f"hermes cron create {shlex.quote(backup_schedule)} "
                f"--name job-hunter-db-backup --no-agent "
                f"--script {shlex.quote(backup_script)} "
                f"--deliver local"
            ),
        },
    ]

    return {
        "schema_version": 1,
        "repo_root": str(resolved_root),
        "model_provider": provider,
        "model_routing": model_routing,
        "excluded_utc_windows": [
            w.model_dump(mode="json") for w in bundle.config.scheduler.excluded_utc_windows
        ],
        "jobs": jobs,
    }


def build_telegram_gateway_config(bundle: RuntimeBundle) -> dict[str, Any]:
    """Return a secret-free, owner-locked Telegram gateway configuration blueprint for Hermes."""
    owner_raw = bundle.env.telegram_owner_user_id.strip()
    owner_valid = bool(owner_raw and NUMERIC_TELEGRAM_ID_RE.match(owner_raw))
    return {
        "schema_version": 1,
        "provider": bundle.config.hermes.model_provider,
        "default_model": bundle.config.hermes.models.telegram_chat,
        "owner_configured": owner_valid,
        "env_contract": {
            "OPENCODE_GO_API_KEY": "${OPENCODE_GO_API_KEY}",
            "TELEGRAM_BOT_TOKEN": "${TELEGRAM_BOT_TOKEN}",
            "TELEGRAM_ALLOWED_USERS": "${TELEGRAM_OWNER_USER_ID}",
            "GATEWAY_ALLOW_ALL_USERS": "false",
        },
        "skills_registered": [f"{SKILL_PREFIX}{slug}" for slug in PRODUCTION_SKILLS],
    }


def probe_configured_models(
    env: EnvSettings,
    bundle: RuntimeBundle,
    *,
    runner: SubprocessRunner | None = None,
    timeout_seconds: int = 45,
) -> dict[str, Any]:
    """Run a live 'Responde solo: OK' preflight against each unique configured Hermes model."""
    if env.llm_provider == "mock" or bundle.config.hermes.provider == "mock":
        return {
            "provider": "mock",
            "skipped": True,
            "all_ok": True,
            "results": [],
        }

    hermes_bin = env.hermes_bin.strip() or "hermes"
    HermesClient._assert_allowed_binary(hermes_bin)
    exec_runner: SubprocessRunner = runner or subprocess.run
    provider = bundle.config.hermes.model_provider
    models = bundle.config.hermes.models

    roles_by_model: dict[str, list[str]] = {}
    for role in ModelTaskRole:
        model_id = models.for_role(role)
        roles_by_model.setdefault(model_id, []).append(role.value)

    child_env = build_sanitized_subprocess_env(opencode_go_api_key=env.opencode_go_api_key)
    results: list[dict[str, Any]] = []
    for model_id, roles in roles_by_model.items():
        argv = [
            hermes_bin,
            "chat",
            "--provider",
            provider,
            "--model",
            model_id,
            "--quiet",
            "-q",
            "Responde solo: OK",
        ]
        ok = False
        error: str | None = None
        hint: str | None = None
        try:
            completed = exec_runner(
                argv,
                env=child_env,
                timeout=timeout_seconds,
                capture_output=True,
                text=True,
                check=False,
            )
        except subprocess.TimeoutExpired:
            error = f"Timed out after {timeout_seconds}s"
        except OSError as exc:
            error = f"Failed to execute {hermes_bin!r}: {exc}"
        else:
            stdout_clean = (completed.stdout or "").strip()
            stderr_clean = (completed.stderr or "").strip()
            if completed.returncode == 0 and "ok" in stdout_clean.lower():
                ok = True
            else:
                detail = (stderr_clean or stdout_clean or f"exit {completed.returncode}")[:300]
                error = detail
                if "anthropic" in detail.lower() or model_id in ANTHROPIC_EXTRA_MODELS:
                    hint = (
                        "Instalá el extra opcional 'anthropic' en el entorno de Hermes o "
                        "cambiá este rol a 'kimi-k3' o 'glm-5.3' en data/config.yaml."
                    )

        entry: dict[str, Any] = {
            "model": model_id,
            "roles": roles,
            "ok": ok,
        }
        if error is not None:
            entry["error"] = error
        if hint is not None:
            entry["hint"] = hint
        results.append(entry)

    return {
        "provider": provider,
        "skipped": False,
        "all_ok": all(item["ok"] for item in results),
        "results": results,
    }


def inspect_setup_status(
    env: EnvSettings,
    pii: PiiSettings,
    bundle: RuntimeBundle,
    *,
    repo_root: Path = DEFAULT_REPO_ROOT,
    hermes_home: Path | None = None,
    probe_models: bool = False,
    runner: SubprocessRunner | None = None,
) -> dict[str, Any]:
    """Inspect installation readiness without ever printing secret or PII values."""
    missing_required: list[str] = []
    if env.llm_provider != "mock" and not env.opencode_go_api_key.strip():
        missing_required.append("OPENCODE_GO_API_KEY")
    owner_id = env.telegram_owner_user_id.strip()
    if not owner_id or not NUMERIC_TELEGRAM_ID_RE.match(owner_id):
        missing_required.append("TELEGRAM_OWNER_USER_ID")

    missing_pii: list[str] = []
    for env_key, value in (
        ("CANDIDATE_FULL_NAME", pii.candidate_full_name),
        ("CANDIDATE_EMAIL", pii.candidate_email),
        ("CANDIDATE_PHONE", pii.candidate_phone),
        ("CANDIDATE_LOCATION", pii.candidate_location),
    ):
        if not value.strip():
            missing_pii.append(env_key)

    resolved_hermes = hermes_home or (Path.home() / ".hermes")
    skills_dir = resolved_hermes / "skills"
    rglob_discovered: set[str] = set()
    if skills_dir.is_dir():
        resolved_skills_dir = skills_dir.resolve()
        # Mirrors Hermes Agent discovery: Path.rglob("SKILL.md") does not follow dir symlinks.
        rglob_discovered = {
            skill_md.parent.name
            for skill_md in resolved_skills_dir.rglob("SKILL.md")
            if skill_md.parent.parent == resolved_skills_dir and skill_md.is_file()
        }

    expected_skills = [f"{SKILL_PREFIX}{slug}" for slug in PRODUCTION_SKILLS]
    installed_skills = [name for name in expected_skills if name in rglob_discovered]
    missing_skills = [name for name in expected_skills if name not in rglob_discovered]
    symlink_invisible_skills = [
        name
        for name in missing_skills
        if (skills_dir / name).is_symlink() and (skills_dir / name / "SKILL.md").is_file()
    ]
    scripts_dir = resolved_hermes / "scripts"
    installed_scripts = [name for name in CRON_SCRIPT_NAMES if (scripts_dir / name).is_file()]
    missing_scripts = [name for name in CRON_SCRIPT_NAMES if name not in installed_scripts]

    configured_models = {
        role.value: bundle.config.hermes.models.for_role(role) for role in ModelTaskRole
    }
    models_requiring_anthropic_extra = sorted(
        {m for m in configured_models.values() if m in ANTHROPIC_EXTRA_MODELS}
    )
    model_preflight = probe_configured_models(env, bundle, runner=runner) if probe_models else None

    frontend_dist_built = (repo_root / "app" / "frontend" / "dist" / "index.html").is_file()
    config_exists = env.jobhunter_config_path.is_file()
    facts_exists = Path(bundle.config.app.master_facts_path).is_file()
    tracks_count = len(bundle.tracks)
    active_tracks_count = sum(1 for t in bundle.tracks.values() if t.enabled)

    if missing_required:
        next_step = "configure_missing_env"
    elif missing_skills or missing_scripts:
        next_step = "sync_hermes_skills"
    elif model_preflight is not None and not model_preflight["all_ok"]:
        next_step = "fix_hermes_models"
    elif not frontend_dist_built:
        next_step = "build_frontend"
    elif active_tracks_count == 0 or not facts_exists:
        next_step = "run_telegram_onboarding"
    else:
        next_step = "ready"

    result: dict[str, Any] = {
        "missing_required_env": missing_required,
        "missing_optional_pii_env": missing_pii,
        "config_exists": config_exists,
        "master_facts_exists": facts_exists,
        "tracks_count": tracks_count,
        "active_tracks_count": active_tracks_count,
        "frontend_dist_built": frontend_dist_built,
        "skills_installed": installed_skills,
        "skills_missing": missing_skills,
        "skills_symlink_invisible": symlink_invisible_skills,
        "cron_scripts_installed": installed_scripts,
        "cron_scripts_missing": missing_scripts,
        "models_requiring_anthropic_extra": models_requiring_anthropic_extra,
        "next_step": next_step,
    }
    if model_preflight is not None:
        result["model_preflight"] = model_preflight
    return result


def write_manifest_files(
    bundle: RuntimeBundle,
    *,
    repo_root: Path = DEFAULT_REPO_ROOT,
    dashboard_url: str = "http://localhost:8000",
) -> tuple[Path, Path]:
    """Write cron-manifest.json and telegram-gateway.json into <data_dir>/hermes/."""
    import json

    out_dir = bundle.env.jobhunter_data_dir / "hermes"
    cron_path = out_dir / "cron-manifest.json"
    gw_path = out_dir / "telegram-gateway.json"

    cron_manifest = build_cron_manifest(
        bundle,
        repo_root=repo_root,
        dashboard_url=dashboard_url,
    )
    gw_config = build_telegram_gateway_config(bundle)

    atomic_write_text(cron_path, json.dumps(cron_manifest, ensure_ascii=False, indent=2) + "\n")
    atomic_write_text(gw_path, json.dumps(gw_config, ensure_ascii=False, indent=2) + "\n")
    return cron_path, gw_path
