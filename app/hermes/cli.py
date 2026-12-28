"""Unified CLI for Hermes Agent crons, Telegram skills, onboarding, and Career Optimizer."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from app.backend.llm.hermes_client import (
    UtcExclusionWindowError,
    is_in_excluded_utc_window,
    score_pending_matches,
)
from app.backend.pipeline import recalculate_lexical_scores, run_ingestion_pipeline
from app.hermes.digest import build_daily_digest, format_digest_telegram
from app.hermes.guard import TelegramAuthError, assert_telegram_owner
from app.hermes.manifest import (
    DEFAULT_REPO_ROOT,
    DEFAULT_SKILLS_SRC,
    build_cron_manifest,
    build_telegram_gateway_config,
    inspect_setup_status,
    sync_scripts_to_hermes_home,
    sync_skills_to_hermes_home,
    write_manifest_files,
)
from app.hermes.optimizer import generate_optimization_proposals, resolve_proposal_decision
from app.hermes.profiles import (
    PiiViolationError,
    save_app_config_yaml,
    save_master_facts_yaml,
    save_track_profile_yaml,
    update_env_vars,
)
from app.shared.backup import BackupIntegrityError, backup_sqlite_db
from app.shared.config import EnvSettings, PiiSettings, RuntimeBundle, load_runtime_bundle


def _parse_now_utc(raw: str | None) -> datetime:
    if not raw:
        return datetime.now(UTC)
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    parsed = datetime.fromisoformat(normalized)
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _load_structured_input(source: str) -> dict[str, Any]:
    raw_text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    loaded = yaml.safe_load(raw_text)
    if not isinstance(loaded, dict):
        msg = "Input payload must be a JSON or YAML object mapping."
        raise ValueError(msg)
    return loaded


def _load_env_and_bundle(
    env_file: Path | None,
    config_override: Path | None,
) -> tuple[EnvSettings, RuntimeBundle]:
    env = EnvSettings(_env_file=env_file) if env_file is not None else EnvSettings()
    if config_override is not None:
        env = env.model_copy(update={"jobhunter_config_path": config_override})
    return env, load_runtime_bundle(env)


def _maybe_check_owner(actor_user_id: str | None, env: EnvSettings, *, required: bool) -> None:
    if required or actor_user_id is not None:
        assert_telegram_owner(actor_user_id, env.telegram_owner_user_id)


def _cmd_ingest(args: argparse.Namespace, bundle: RuntimeBundle) -> int:
    now_utc = _parse_now_utc(args.now_utc)
    if args.respect_quiet_hours and is_in_excluded_utc_window(now_utc, bundle.config.scheduler):
        print(
            json.dumps(
                {
                    "skipped": True,
                    "reason": "excluded_utc_window",
                    "checked_at_utc": now_utc.isoformat().replace("+00:00", "Z"),
                },
                ensure_ascii=False,
            )
        )
        return 0
    report = run_ingestion_pipeline(bundle, dry_run=args.dry_run)
    print(report.to_json())
    return 0


def _cmd_digest(args: argparse.Namespace, bundle: RuntimeBundle) -> int:
    now_utc = _parse_now_utc(args.now_utc)
    scored_count = 0
    scoring_skipped = False
    if not args.skip_scoring:
        try:
            scored_count = score_pending_matches(
                bundle,
                limit=args.score_limit,
                respect_exclusion_windows=args.respect_quiet_hours,
                now_utc=now_utc,
            )
        except UtcExclusionWindowError:
            scoring_skipped = True

    digest = build_daily_digest(
        bundle,
        dashboard_url=args.dashboard_url,
        top_per_track=args.top_per_track,
    )
    digest["scored_now"] = scored_count
    digest["scoring_skipped_quiet_hours"] = scoring_skipped

    if args.format == "telegram":
        print(format_digest_telegram(digest))
    else:
        print(json.dumps(digest, ensure_ascii=False, indent=2))
    return 0


def _cmd_optimizer_run(args: argparse.Namespace, bundle: RuntimeBundle) -> int:
    now_utc = _parse_now_utc(args.now_utc)
    try:
        report = generate_optimization_proposals(
            bundle,
            respect_exclusion_windows=args.respect_quiet_hours,
            now_utc=now_utc,
        )
    except UtcExclusionWindowError:
        print(
            json.dumps(
                {
                    "skipped": True,
                    "reason": "excluded_utc_window",
                    "checked_at_utc": now_utc.isoformat().replace("+00:00", "Z"),
                },
                ensure_ascii=False,
            )
        )
        return 0

    if args.format == "telegram":
        print(report.telegram_message)
    else:
        print(report.model_dump_json(indent=2))
    return 0


def _cmd_proposal_decide(args: argparse.Namespace, bundle: RuntimeBundle) -> int:
    resolved = resolve_proposal_decision(
        bundle,
        callback_data=args.callback,
        actor_user_id=args.actor_user_id,
    )
    print(resolved.model_dump_json(indent=2))
    return 0


def _cmd_profile_save_facts(
    args: argparse.Namespace, env: EnvSettings, bundle: RuntimeBundle
) -> int:
    _maybe_check_owner(args.actor_user_id, env, required=args.require_owner)
    payload = _load_structured_input(args.input)
    facts_path = Path(bundle.config.app.master_facts_path)
    saved = save_master_facts_yaml(payload, facts_path)
    print(
        json.dumps(
            {
                "saved": True,
                "evidence_count": len(saved.all_evidence_ids()),
            },
            ensure_ascii=False,
        )
    )
    return 0


def _cmd_profile_save_track(
    args: argparse.Namespace, env: EnvSettings, bundle: RuntimeBundle
) -> int:
    _maybe_check_owner(args.actor_user_id, env, required=args.require_owner)
    payload = _load_structured_input(args.input)
    tracks_dir = Path(bundle.config.app.tracks_dir)
    profile, _ = save_track_profile_yaml(
        payload,
        tracks_dir,
        db_path=bundle.env.jobhunter_db_path,
    )
    print(
        json.dumps(
            {
                "saved": True,
                "track_id": profile.track_id,
                "enabled": profile.enabled,
            },
            ensure_ascii=False,
        )
    )
    return 0


def _cmd_profile_save_config(args: argparse.Namespace, env: EnvSettings) -> int:
    _maybe_check_owner(args.actor_user_id, env, required=args.require_owner)
    payload = _load_structured_input(args.input)
    saved = save_app_config_yaml(payload, env.jobhunter_config_path)
    print(
        json.dumps(
            {
                "saved": True,
                "model_provider": saved.hermes.model_provider,
                "ingestors_count": len(saved.ingestors),
            },
            ensure_ascii=False,
        )
    )
    return 0


def _cmd_env_set(args: argparse.Namespace, env: EnvSettings) -> int:
    _maybe_check_owner(args.actor_user_id, env, required=args.require_owner)
    payload = _load_structured_input(args.input)
    updates = {str(k): str(v) for k, v in payload.items()}
    target_env = args.env_path or args.env_file or Path(".env")
    updated_keys = update_env_vars(target_env, updates)
    print(json.dumps({"updated_keys": updated_keys}, ensure_ascii=False))
    return 0


def _cmd_sync_skills(args: argparse.Namespace) -> int:
    hermes_home = args.hermes_home or (Path.home() / ".hermes")
    installed = sync_skills_to_hermes_home(DEFAULT_SKILLS_SRC, hermes_home, mode=args.mode)
    installed_scripts = sync_scripts_to_hermes_home(hermes_home, repo_root=DEFAULT_REPO_ROOT)
    print(
        json.dumps(
            {
                "hermes_home": str(hermes_home),
                "mode": args.mode,
                "installed": [str(p) for p in installed],
                "installed_scripts": [str(p) for p in installed_scripts],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _cmd_render_crons(args: argparse.Namespace, bundle: RuntimeBundle) -> int:
    if args.write_to_data:
        cron_path, gw_path = write_manifest_files(
            bundle,
            repo_root=DEFAULT_REPO_ROOT,
            dashboard_url=args.dashboard_url,
        )
        print(
            json.dumps(
                {
                    "cron_manifest_path": str(cron_path),
                    "telegram_gateway_path": str(gw_path),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    manifest = build_cron_manifest(
        bundle,
        repo_root=DEFAULT_REPO_ROOT,
        dashboard_url=args.dashboard_url,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


def _cmd_gateway_config(bundle: RuntimeBundle) -> int:
    print(json.dumps(build_telegram_gateway_config(bundle), ensure_ascii=False, indent=2))
    return 0


def _cmd_check_setup(args: argparse.Namespace, env: EnvSettings, bundle: RuntimeBundle) -> int:
    pii = PiiSettings(_env_file=args.env_file) if args.env_file is not None else PiiSettings()
    status = inspect_setup_status(
        env,
        pii,
        bundle,
        repo_root=DEFAULT_REPO_ROOT,
        hermes_home=args.hermes_home,
        probe_models=args.probe_models,
    )
    print(json.dumps(status, ensure_ascii=False, indent=2))
    return 0


def _cmd_backup_db(args: argparse.Namespace, env: EnvSettings) -> int:
    backup_dir = args.backup_dir or (env.jobhunter_data_dir / "backups")
    result = backup_sqlite_db(
        env.jobhunter_db_path,
        backup_dir,
        keep_last=args.keep_last,
    )
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 0


def _cmd_recalculate_scores(args: argparse.Namespace, bundle: RuntimeBundle) -> int:
    now_utc = _parse_now_utc(args.now_utc) if args.now_utc else None
    updated = recalculate_lexical_scores(
        bundle,
        track_id=args.track_id,
        now_utc=now_utc,
    )
    print(
        json.dumps(
            {
                "updated_matches": updated,
                "track_id": args.track_id,
            },
            ensure_ascii=False,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.hermes.cli",
        description="Hermes Agent integration CLI for job-hunter (opencode-go + Telegram).",
    )
    parser.add_argument("--env-file", type=Path, default=None, help="Optional .env path.")
    parser.add_argument("--config", type=Path, default=None, help="Optional config.yaml override.")

    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", help="Run $0 ingestion + prefilter pipeline (--no-agent).")
    p_ingest.add_argument("--dry-run", action="store_true")
    p_ingest.add_argument("--respect-quiet-hours", action="store_true")
    p_ingest.add_argument("--now-utc", type=str, default=None)

    p_digest = sub.add_parser("digest", help="Score pending offers and build daily digest.")
    p_digest.add_argument("--score-limit", type=int, default=50)
    p_digest.add_argument("--skip-scoring", action="store_true")
    p_digest.add_argument("--dashboard-url", type=str, default="http://localhost:8000")
    p_digest.add_argument("--top-per-track", type=int, default=5)
    p_digest.add_argument("--format", choices=("json", "telegram"), default="json")
    p_digest.add_argument("--respect-quiet-hours", action="store_true")
    p_digest.add_argument("--now-utc", type=str, default=None)

    p_opt = sub.add_parser("optimizer-run", help="Run Career Optimizer and persist proposals.")
    p_opt.add_argument("--respect-quiet-hours", action="store_true")
    p_opt.add_argument("--now-utc", type=str, default=None)
    p_opt.add_argument("--format", choices=("json", "telegram"), default="json")

    p_dec = sub.add_parser("proposal-decide", help="Approve or reject a stored optimizer proposal.")
    p_dec.add_argument("--callback", required=True, help="Telegram callback_data (opt:...).")
    p_dec.add_argument("--actor-user-id", required=True, help="Numeric Telegram sender user ID.")

    for name, help_text in (
        ("profile-save-facts", "Validate (anti-PII) and save master_facts.yaml."),
        ("profile-save-track", "Validate (anti-PII) and save tracks/<slug>.yaml + sync DB."),
        ("profile-save-config", "Validate and save data/config.yaml."),
    ):
        p_prof = sub.add_parser(name, help=help_text)
        p_prof.add_argument("--input", required=True, help="JSON/YAML file path or '-' for stdin.")
        p_prof.add_argument("--actor-user-id", default=None)
        p_prof.add_argument("--require-owner", action="store_true")

    p_env = sub.add_parser("env-set", help="Safely update whitelisted .env keys (0600).")
    p_env.add_argument(
        "--input", required=True, help="JSON/YAML object file path or '-' for stdin."
    )
    p_env.add_argument("--env-path", type=Path, default=None)
    p_env.add_argument("--actor-user-id", default=None)
    p_env.add_argument("--require-owner", action="store_true")

    p_sync = sub.add_parser("sync-skills", help="Install production skills into HERMES_HOME.")
    p_sync.add_argument("--hermes-home", type=Path, default=None)
    p_sync.add_argument("--mode", choices=("copy", "symlink"), default="copy")

    p_crons = sub.add_parser("render-crons", help="Render opencode-go cron manifest from config.")
    p_crons.add_argument("--dashboard-url", type=str, default="http://localhost:8000")
    p_crons.add_argument("--write-to-data", action="store_true")

    sub.add_parser("gateway-config", help="Print secret-free Telegram gateway config blueprint.")

    p_check = sub.add_parser(
        "check-setup", help="Inspect setup readiness without printing secrets."
    )
    p_check.add_argument("--hermes-home", type=Path, default=None)
    p_check.add_argument(
        "--probe-models",
        action="store_true",
        help="Run a live 'Responde solo: OK' probe against each configured Hermes model.",
    )

    p_backup = sub.add_parser(
        "backup-db", help="Run a WAL-safe online SQLite backup with integrity check and rotation."
    )
    p_backup.add_argument("--backup-dir", type=Path, default=None)
    p_backup.add_argument("--keep-last", type=int, default=14)

    p_recalc = sub.add_parser(
        "recalculate-scores",
        help="Recalculate lexical scores for existing matches without touching LLM scores.",
    )
    p_recalc.add_argument("--track-id", type=str, default=None)
    p_recalc.add_argument("--now-utc", type=str, default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        env, bundle = _load_env_and_bundle(args.env_file, args.config)
        if args.command == "ingest":
            return _cmd_ingest(args, bundle)
        if args.command == "digest":
            return _cmd_digest(args, bundle)
        if args.command == "optimizer-run":
            return _cmd_optimizer_run(args, bundle)
        if args.command == "proposal-decide":
            return _cmd_proposal_decide(args, bundle)
        if args.command == "profile-save-facts":
            return _cmd_profile_save_facts(args, env, bundle)
        if args.command == "profile-save-track":
            return _cmd_profile_save_track(args, env, bundle)
        if args.command == "profile-save-config":
            return _cmd_profile_save_config(args, env)
        if args.command == "env-set":
            return _cmd_env_set(args, env)
        if args.command == "sync-skills":
            return _cmd_sync_skills(args)
        if args.command == "render-crons":
            return _cmd_render_crons(args, bundle)
        if args.command == "gateway-config":
            return _cmd_gateway_config(bundle)
        if args.command == "check-setup":
            return _cmd_check_setup(args, env, bundle)
        if args.command == "backup-db":
            return _cmd_backup_db(args, env)
        if args.command == "recalculate-scores":
            return _cmd_recalculate_scores(args, bundle)
        parser.error(f"Unknown command: {args.command}")
        return 2
    except TelegramAuthError as exc:
        print(f"AUTH ERROR: {exc}", file=sys.stderr)
        return 2
    except (
        PiiViolationError,
        BackupIntegrityError,
        ValueError,
        KeyError,
        FileNotFoundError,
    ) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
