"""Unified CLI for Hermes Agent crons, Telegram skills, onboarding, and multi-user ops."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from app.backend.api.schemas import ApplicationUpdateRequest
from app.backend.api.service import list_jobs, list_users, upsert_application_for_job
from app.backend.llm.hermes_client import (
    UtcExclusionWindowError,
    is_in_excluded_utc_window,
    score_pending_matches,
)
from app.backend.pipeline import (
    clean_expired_jobs,
    recalculate_lexical_scores,
    reject_job_permanently,
    run_ingestion_pipeline,
)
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
    assign_missing_evidence_ids,
    save_app_config_yaml,
    save_master_facts_yaml,
    save_track_profile_yaml,
    save_user_profile_yaml,
    update_env_vars,
)
from app.shared.backup import BackupIntegrityError, backup_sqlite_db
from app.shared.config import EnvSettings, PiiSettings, RuntimeBundle, load_user_bundle
from app.shared.contracts import ApplicationStatus
from app.shared.db import init_db

_TERMINAL_OR_APPLIED_STATUSES: frozenset[str] = frozenset(
    {
        ApplicationStatus.APPLIED.value,
        ApplicationStatus.REPLIED.value,
        ApplicationStatus.INTERVIEW.value,
        ApplicationStatus.OFFER.value,
        ApplicationStatus.REJECTED.value,
        ApplicationStatus.ARCHIVED.value,
    }
)
_APPLIED_FAMILY_STATUSES: frozenset[str] = frozenset(
    {
        ApplicationStatus.APPLIED.value,
        ApplicationStatus.REPLIED.value,
        ApplicationStatus.INTERVIEW.value,
        ApplicationStatus.OFFER.value,
    }
)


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


def _load_env(env_file: Path | None, config_override: Path | None) -> EnvSettings:
    env = EnvSettings(_env_file=env_file) if env_file is not None else EnvSettings()
    if config_override is not None:
        env = env.model_copy(update={"jobhunter_config_path": config_override})
    return env


def _load_env_and_bundle(
    env_file: Path | None,
    config_override: Path | None,
    *,
    user_id: str | None = None,
) -> tuple[EnvSettings, RuntimeBundle]:
    env = _load_env(env_file, config_override)
    return env, load_user_bundle(env, user_id=user_id)


def _maybe_check_owner(actor_user_id: str | None, env: EnvSettings, *, required: bool) -> None:
    if required or actor_user_id is not None:
        assert_telegram_owner(actor_user_id, env.telegram_owner_user_id)


def _parse_ingestor_filters(raw_items: list[str] | None) -> list[str] | None:
    if not raw_items:
        return None
    parsed = [part.strip() for item in raw_items for part in item.split(",") if part.strip()]
    return parsed or None


def _resolve_target_track_id(bundle: RuntimeBundle, requested: str | None) -> str:
    if requested is not None:
        if requested not in bundle.tracks:
            msg = f"Unknown track_id {requested!r} for user {bundle.user.user_id!r}"
            raise KeyError(msg)
        return requested
    default_track = next((t.track_id for t in bundle.tracks.values() if t.is_default), None)
    if default_track is not None:
        return default_track
    enabled_track = next((t.track_id for t in bundle.tracks.values() if t.enabled), None)
    if enabled_track is not None:
        return enabled_track
    if bundle.tracks:
        return next(iter(bundle.tracks))
    msg = f"No tracks configured for user {bundle.user.user_id!r}"
    raise ValueError(msg)


def _cmd_user_list(env: EnvSettings) -> int:
    resp = list_users(env)
    print(json.dumps(resp.model_dump(mode="json"), ensure_ascii=False, indent=2))
    return 0


def _cmd_user_create(args: argparse.Namespace, env: EnvSettings) -> int:
    _maybe_check_owner(args.actor_user_id, env, required=args.require_owner)
    payload = {
        "schema_version": 1,
        "user_id": args.user_id,
        "display_name": args.display_name,
        "cv_enabled": args.cv_enabled,
        "default_max_active_days": args.default_max_active_days,
    }
    users_dir = env.jobhunter_data_dir / "users"
    profile, path = save_user_profile_yaml(payload, users_dir, db_path=env.jobhunter_db_path)
    print(
        json.dumps(
            {
                "created": True,
                "user_id": profile.user_id,
                "display_name": profile.display_name,
                "cv_enabled": profile.cv_enabled,
                "default_max_active_days": profile.default_max_active_days,
                "path": str(path),
            },
            ensure_ascii=False,
        )
    )
    return 0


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
    only_ingestors = _parse_ingestor_filters(args.ingestors)
    report = run_ingestion_pipeline(
        bundle,
        dry_run=args.dry_run,
        only_ingestors=only_ingestors,
        track_id=args.track_id,
        clean_before=not args.no_clean,
        now_utc=now_utc,
    )
    print(report.to_json())
    return 0


def _cmd_clean(args: argparse.Namespace, bundle: RuntimeBundle) -> int:
    now_utc = _parse_now_utc(args.now_utc) if args.now_utc else None
    report = clean_expired_jobs(
        bundle,
        track_id=args.track_id,
        max_days_override=args.max_days,
        now_utc=now_utc,
    )
    print(
        json.dumps(
            {
                "user_id": report.user_id,
                "removed_matches": report.removed_matches,
                "removed_orphan_jobs": report.removed_orphan_jobs,
                "protected_kept": report.protected_kept,
            },
            ensure_ascii=False,
        )
    )
    return 0


def _cmd_top(args: argparse.Namespace, bundle: RuntimeBundle) -> int:
    track_id = _resolve_target_track_id(bundle, args.track_id)
    fetch_limit = max(args.count * 3, args.count) if not args.include_applied else args.count
    jobs_resp = list_jobs(
        bundle,
        track_id=track_id,
        prefilter_only=True,
        limit=fetch_limit,
        scope_to_user=True,
    )
    items: list[dict[str, Any]] = []
    for entry in jobs_resp.items:
        url = (entry.job.url or "").strip()
        if not url:
            continue
        app_status = entry.application.status.value if entry.application else None
        if not args.include_applied and app_status in _TERMINAL_OR_APPLIED_STATUSES:
            continue
        items.append(
            {
                "job_id": entry.job.id,
                "title": entry.job.title,
                "company": entry.job.company,
                "location": entry.job.location,
                "source_id": entry.job.source_id,
                "url": url,
                "track_id": track_id,
                "lexical_score": entry.match.lexical_score if entry.match else None,
                "score_grade": (
                    entry.match.score_grade.value
                    if entry.match and entry.match.score_grade
                    else None
                ),
                "score_numeric": entry.match.score_numeric if entry.match else None,
                "application_status": app_status,
            }
        )
        if len(items) >= args.count:
            break

    payload = {
        "user_id": bundle.user.user_id,
        "track_id": track_id,
        "count": len(items),
        "items": items,
    }
    if args.format == "telegram":
        if not items:
            print(
                f"Sin ofertas pendientes para {bundle.user.display_name} ({track_id}). "
                "Verificá con `stats`."
            )
            return 0
        lines = [f"Top {len(items)} ofertas para {bundle.user.display_name} (perfil {track_id}):"]
        for idx, item in enumerate(items, start=1):
            score_label = (
                f"IA {item['score_numeric']:.0f}"
                if item["score_numeric"] is not None
                else f"Score {item['lexical_score']:.1f}"
                if item["lexical_score"] is not None
                else "Sin score"
            )
            lines.append(
                f"{idx}. [ID {item['job_id']}] {item['title']} — {item['company']} "
                f"({score_label})\n   {item['url']}"
            )
        print("\n".join(lines))
        return 0

    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_stats(args: argparse.Namespace, bundle: RuntimeBundle) -> int:
    user_id = bundle.user.user_id
    track_id = args.track_id
    if track_id is not None and track_id not in bundle.tracks:
        msg = f"Unknown track_id {track_id!r} for user {user_id!r}"
        raise KeyError(msg)

    conn = init_db(bundle.env.jobhunter_db_path)
    try:
        match_where = "jm.user_id = ?"
        match_params: list[Any] = [user_id]
        if track_id is not None:
            match_where += " AND jm.track_id = ?"
            match_params.append(track_id)

        rows = conn.execute(
            f"""
            SELECT jm.prefilter_passed, a.status AS app_status
            FROM job_matches AS jm
            LEFT JOIN applications AS a
                ON a.user_id = jm.user_id AND a.job_id = jm.job_id AND a.track_id = jm.track_id
            WHERE {match_where};
            """,
            tuple(match_params),
        ).fetchall()

        rej_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM permanent_rejects WHERE user_id = ?;",
            (user_id,),
        ).fetchone()
        rejected_permanent = int(rej_row["cnt"]) if rej_row else 0
    finally:
        conn.close()

    by_status: dict[str, int] = {}
    matched_total = len(rows)
    prefilter_passed = 0
    review_pending = 0
    applied_count = 0
    shortlisted_count = 0
    prepared_count = 0
    archived_count = 0

    for row in rows:
        passed = bool(row["prefilter_passed"])
        status = str(row["app_status"]) if row["app_status"] else "new"
        by_status[status] = by_status.get(status, 0) + 1
        if passed:
            prefilter_passed += 1
            if status not in _TERMINAL_OR_APPLIED_STATUSES:
                review_pending += 1
        if status in _APPLIED_FAMILY_STATUSES:
            applied_count += 1
        elif status == ApplicationStatus.SHORTLISTED.value:
            shortlisted_count += 1
        elif status == ApplicationStatus.PREPARED.value:
            prepared_count += 1
        elif status == ApplicationStatus.ARCHIVED.value:
            archived_count += 1

    payload = {
        "user_id": user_id,
        "track_id": track_id,
        "matched_total": matched_total,
        "prefilter_passed": prefilter_passed,
        "review_pending": review_pending,
        "shortlisted": shortlisted_count,
        "prepared": prepared_count,
        "applied": applied_count,
        "archived": archived_count,
        "rejected_permanent": rejected_permanent,
        "by_status": by_status,
    }
    if args.format == "telegram":
        scope = f"perfil {track_id}" if track_id else "todos los perfiles"
        print(
            "\n".join(
                [
                    f"Estadísticas para {bundle.user.display_name} ({scope}):",
                    f"- Pendientes de revisión: {review_pending}",
                    f"- Guardadas / preparadas: {shortlisted_count + prepared_count}",
                    f"- Postuladas / en proceso: {applied_count}",
                    f"- Rechazadas definitivamente: {rejected_permanent}",
                    f"- Total coincidencias: {matched_total}",
                ]
            )
        )
        return 0
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_reject(args: argparse.Namespace, bundle: RuntimeBundle) -> int:
    rejected = reject_job_permanently(
        bundle,
        job_id=args.job_id,
        track_id=args.track_id,
    )
    print(
        json.dumps(
            {
                "user_id": bundle.user.user_id,
                "job_id": args.job_id,
                "track_id": args.track_id,
                "rejected": rejected,
            },
            ensure_ascii=False,
        )
    )
    return 0 if rejected else 1


def _cmd_apply(args: argparse.Namespace, bundle: RuntimeBundle) -> int:
    track_id = _resolve_target_track_id(bundle, args.track_id)
    status = ApplicationStatus(args.status)
    item = upsert_application_for_job(
        bundle,
        job_id=args.job_id,
        track_id=track_id,
        update=ApplicationUpdateRequest(status=status, notes=args.notes),
    )
    print(
        json.dumps(
            {
                "user_id": bundle.user.user_id,
                "job_id": args.job_id,
                "track_id": track_id,
                "status": item.application.status.value,
                "applied_at": (
                    item.application.applied_at.isoformat() if item.application.applied_at else None
                ),
                "url": item.job.url,
            },
            ensure_ascii=False,
        )
    )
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
    digest["user_id"] = bundle.user.user_id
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
    payload = assign_missing_evidence_ids(_load_structured_input(args.input))
    facts_path = bundle.resolved_master_facts_path
    saved = save_master_facts_yaml(payload, facts_path)
    print(
        json.dumps(
            {
                "saved": True,
                "user_id": bundle.user.user_id,
                "path": str(facts_path),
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
    tracks_dir = bundle.resolved_tracks_dir
    profile, path = save_track_profile_yaml(
        payload,
        tracks_dir,
        db_path=bundle.env.jobhunter_db_path,
        user_id=bundle.user.user_id,
    )
    print(
        json.dumps(
            {
                "saved": True,
                "user_id": bundle.user.user_id,
                "track_id": profile.track_id,
                "enabled": profile.enabled,
                "is_default": profile.is_default,
                "path": str(path),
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
                "user_id": bundle.user.user_id,
                "updated_matches": updated,
                "track_id": args.track_id,
            },
            ensure_ascii=False,
        )
    )
    return 0


def _add_user_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--user",
        default=argparse.SUPPRESS,
        help="Target user_id under data/users/<user_id>/.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.hermes.cli",
        description="Hermes Agent integration CLI for job-hunter (multi-user YAML + opencode-go).",
    )
    parser.add_argument("--env-file", type=Path, default=None, help="Optional .env path.")
    parser.add_argument("--config", type=Path, default=None, help="Optional config.yaml override.")
    parser.add_argument("--user", type=str, default=None, help="Optional target user_id.")

    sub = parser.add_subparsers(dest="command", required=True)

    p_user = sub.add_parser("user", help="List or create dynamic users under data/users/.")
    user_sub = p_user.add_subparsers(dest="user_command", required=True)
    user_sub.add_parser("list", help="List 0..N configured users and counts.")
    p_user_create = user_sub.add_parser("create", help="Create a new user profile YAML + DB row.")
    p_user_create.add_argument("--user-id", required=True, help="Slug (a-z, 0-9, -).")
    p_user_create.add_argument("--display-name", required=True, help="Visible display name.")
    cv_group = p_user_create.add_mutually_exclusive_group()
    cv_group.add_argument("--cv-enabled", dest="cv_enabled", action="store_true", default=True)
    cv_group.add_argument("--no-cv", dest="cv_enabled", action="store_false")
    p_user_create.add_argument("--default-max-active-days", type=int, default=14)
    p_user_create.add_argument("--actor-user-id", default=None)
    p_user_create.add_argument("--require-owner", action="store_true")

    p_ingest = sub.add_parser("ingest", help="Run $0 ingestion + prefilter pipeline (--no-agent).")
    _add_user_flag(p_ingest)
    p_ingest.add_argument(
        "--ingestor",
        action="append",
        dest="ingestors",
        default=None,
        help="Limit run to specific ingestor_id(s) (repeatable or comma-separated).",
    )
    p_ingest.add_argument("--track-id", type=str, default=None)
    p_ingest.add_argument("--no-clean", action="store_true")
    p_ingest.add_argument("--dry-run", action="store_true")
    p_ingest.add_argument("--respect-quiet-hours", action="store_true")
    p_ingest.add_argument("--now-utc", type=str, default=None)

    p_clean = sub.add_parser("clean", help="Remove expired ignored matches preserving Kanban.")
    _add_user_flag(p_clean)
    p_clean.add_argument("--track-id", type=str, default=None)
    p_clean.add_argument("--max-days", type=int, default=None)
    p_clean.add_argument("--now-utc", type=str, default=None)

    p_top = sub.add_parser("top", help="Show top active offers with mandatory links.")
    _add_user_flag(p_top)
    p_top.add_argument("--track-id", type=str, default=None)
    p_top.add_argument("--count", type=int, default=10)
    p_top.add_argument("--include-applied", action="store_true")
    p_top.add_argument("--format", choices=("json", "telegram"), default="json")

    p_stats = sub.add_parser("stats", help="Show exact match/application/reject counts for user.")
    _add_user_flag(p_stats)
    p_stats.add_argument("--track-id", type=str, default=None)
    p_stats.add_argument("--format", choices=("json", "telegram"), default="json")

    p_reject = sub.add_parser("reject", help="Permanently reject a job_id for the user.")
    _add_user_flag(p_reject)
    p_reject.add_argument("job_id", type=int)
    p_reject.add_argument("--track-id", type=str, default=None)

    p_apply = sub.add_parser("apply", help="Mark a job_id as applied (or Kanban status).")
    _add_user_flag(p_apply)
    p_apply.add_argument("job_id", type=int)
    p_apply.add_argument("--track-id", type=str, default=None)
    p_apply.add_argument(
        "--status",
        choices=tuple(s.value for s in ApplicationStatus),
        default=ApplicationStatus.APPLIED.value,
    )
    p_apply.add_argument("--notes", type=str, default=None)

    p_digest = sub.add_parser("digest", help="Score pending offers and build daily digest.")
    _add_user_flag(p_digest)
    p_digest.add_argument("--score-limit", type=int, default=50)
    p_digest.add_argument("--skip-scoring", action="store_true")
    p_digest.add_argument("--dashboard-url", type=str, default="http://localhost:8000")
    p_digest.add_argument("--top-per-track", type=int, default=5)
    p_digest.add_argument("--format", choices=("json", "telegram"), default="json")
    p_digest.add_argument("--respect-quiet-hours", action="store_true")
    p_digest.add_argument("--now-utc", type=str, default=None)

    p_opt = sub.add_parser("optimizer-run", help="Run Career Optimizer and persist proposals.")
    _add_user_flag(p_opt)
    p_opt.add_argument("--respect-quiet-hours", action="store_true")
    p_opt.add_argument("--now-utc", type=str, default=None)
    p_opt.add_argument("--format", choices=("json", "telegram"), default="json")

    p_dec = sub.add_parser("proposal-decide", help="Approve or reject a stored optimizer proposal.")
    _add_user_flag(p_dec)
    p_dec.add_argument("--callback", required=True, help="Telegram callback_data (opt:...).")
    p_dec.add_argument("--actor-user-id", required=True, help="Numeric Telegram sender user ID.")

    for name, help_text in (
        ("profile-save-facts", "Validate (anti-PII) and save master_facts.yaml."),
        ("profile-save-track", "Validate (anti-PII) and save tracks/<slug>.yaml + sync DB."),
        ("profile-save-config", "Validate and save data/config.yaml."),
    ):
        p_prof = sub.add_parser(name, help=help_text)
        _add_user_flag(p_prof)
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
    _add_user_flag(p_crons)
    p_crons.add_argument("--dashboard-url", type=str, default="http://localhost:8000")
    p_crons.add_argument("--write-to-data", action="store_true")

    p_gw = sub.add_parser(
        "gateway-config", help="Print secret-free Telegram gateway config blueprint."
    )
    _add_user_flag(p_gw)

    p_check = sub.add_parser(
        "check-setup", help="Inspect setup readiness without printing secrets."
    )
    _add_user_flag(p_check)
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
    _add_user_flag(p_recalc)
    p_recalc.add_argument("--track-id", type=str, default=None)
    p_recalc.add_argument("--now-utc", type=str, default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        env = _load_env(args.env_file, args.config)
        if args.command == "user":
            if args.user_command == "list":
                return _cmd_user_list(env)
            if args.user_command == "create":
                return _cmd_user_create(args, env)
            parser.error(f"Unknown user command: {args.user_command}")
            return 2
        if args.command == "profile-save-config":
            return _cmd_profile_save_config(args, env)
        if args.command == "env-set":
            return _cmd_env_set(args, env)
        if args.command == "sync-skills":
            return _cmd_sync_skills(args)
        if args.command == "backup-db":
            return _cmd_backup_db(args, env)

        _, bundle = _load_env_and_bundle(
            args.env_file,
            args.config,
            user_id=getattr(args, "user", None),
        )
        if args.command == "ingest":
            return _cmd_ingest(args, bundle)
        if args.command == "clean":
            return _cmd_clean(args, bundle)
        if args.command == "top":
            return _cmd_top(args, bundle)
        if args.command == "stats":
            return _cmd_stats(args, bundle)
        if args.command == "reject":
            return _cmd_reject(args, bundle)
        if args.command == "apply":
            return _cmd_apply(args, bundle)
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
        if args.command == "render-crons":
            return _cmd_render_crons(args, bundle)
        if args.command == "gateway-config":
            return _cmd_gateway_config(bundle)
        if args.command == "check-setup":
            return _cmd_check_setup(args, env, bundle)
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
