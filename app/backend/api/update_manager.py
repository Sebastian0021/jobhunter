"""Detached 1-click system update manager (check, apply, status, and CLI runner)."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import tempfile
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from app.backend.api.schemas import (
    UpdateCheckView,
    UpdateJobStatusLiteral,
    UpdateKindLiteral,
    UpdateStatusView,
)
from app.shared.config import EnvSettings
from app.shared.update_verify import (
    _atomic_write_json,
    classify_update,
    extract_changelog_section,
    get_project_version,
)

STATUS_FILENAME = "last-update-status.json"
LOG_FILENAME = "last-update.log"
DEFAULT_REMOTE = "origin"
DEFAULT_BRANCH = "main"
DEFAULT_LOG_TAIL_LINES = 80
DEFAULT_FETCH_TIMEOUT = 20.0

_RESTART_MARKERS: tuple[str, ...] = (
    "reiniciando",
    "restarting",
    "verificando salud post-reinicio",
    "verificando /health",
    "deteniendo proceso uvicorn",
    "iniciando uvicorn",
    "ejecutando comando de reinicio",
)

_VALID_STATUSES: set[str] = {"idle", "running", "restarting", "completed", "error"}
_VALID_KINDS: set[str] = {"none", "patch", "minor", "major"}


class UpdateConflictError(RuntimeError):
    """Raised when an update job is already running or restarting."""


class UpdateBlockedError(RuntimeError):
    """Raised when an update cannot be applied due to repo/state preconditions."""


class UpdateMajorRequiredError(RuntimeError):
    """Raised when a MAJOR update is requested without explicit allow_major confirmation."""


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _backups_dir(env: EnvSettings) -> Path:
    return env.jobhunter_data_dir / "backups"


def _status_file_path(env: EnvSettings) -> Path:
    return _backups_dir(env) / STATUS_FILENAME


def _log_file_path(env: EnvSettings) -> Path:
    return _backups_dir(env) / LOG_FILENAME


def _write_status_file(path: Path, payload: dict[str, Any]) -> None:
    _atomic_write_json(path, payload)


def _read_status_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return raw if isinstance(raw, dict) else None


def _read_log_tail(log_path: Path, max_lines: int = DEFAULT_LOG_TAIL_LINES) -> str:
    if max_lines <= 0 or not log_path.is_file():
        return ""
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as handle:
            lines = deque((line.rstrip("\r\n") for line in handle), maxlen=max_lines)
    except OSError:
        return ""
    return "\n".join(lines)


def _is_pid_alive(pid: int | None) -> bool:
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _run_git(
    repo_root: Path,
    args: list[str],
    *,
    timeout: float = DEFAULT_FETCH_TIMEOUT,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _is_working_tree_clean(repo_root: Path) -> bool:
    try:
        unstaged = _run_git(repo_root, ["diff", "--quiet"], timeout=10.0)
        if unstaged.returncode != 0:
            return False
        staged = _run_git(repo_root, ["diff", "--cached", "--quiet"], timeout=10.0)
        return staged.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def _git_rev_parse(repo_root: Path, ref: str) -> str | None:
    try:
        res = _run_git(repo_root, ["rev-parse", ref], timeout=10.0)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if res.returncode != 0:
        return None
    value = res.stdout.strip()
    return value or None


def _read_remote_version_and_changelog(
    repo_root: Path,
    remote_ref: str,
) -> tuple[str | None, str, str | None]:
    """Return (target_version, changelog_notes, error_reason_es)."""
    try:
        py_res = _run_git(repo_root, ["show", f"{remote_ref}:pyproject.toml"], timeout=10.0)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return None, "", f"No se pudo leer pyproject.toml desde {remote_ref} ({exc})."
    if py_res.returncode != 0 or not py_res.stdout.strip():
        return None, "", f"No se encontró pyproject.toml en la rama remota {remote_ref}."

    with tempfile.TemporaryDirectory(prefix="jobhunter-upd-") as tmp_str:
        tmp_dir = Path(tmp_str)
        tmp_py = tmp_dir / "pyproject.toml"
        tmp_py.write_text(py_res.stdout, encoding="utf-8")
        try:
            target_version = get_project_version(tmp_py)
        except (ValueError, OSError) as exc:
            return None, "", f"Versión inválida en {remote_ref}/pyproject.toml ({exc})."

        changelog_notes = ""
        try:
            cl_res = _run_git(repo_root, ["show", f"{remote_ref}:CHANGELOG.md"], timeout=10.0)
            if cl_res.returncode == 0 and cl_res.stdout:
                tmp_cl = tmp_dir / "CHANGELOG.md"
                tmp_cl.write_text(cl_res.stdout, encoding="utf-8")
                changelog_notes = extract_changelog_section(tmp_cl, target_version)
        except (subprocess.TimeoutExpired, OSError):
            changelog_notes = ""

    return target_version, changelog_notes, None


def _coerce_status(raw: Any) -> UpdateJobStatusLiteral:
    if isinstance(raw, str) and raw in _VALID_STATUSES:
        return cast(UpdateJobStatusLiteral, raw)
    return "idle"


def _coerce_kind(raw: Any) -> UpdateKindLiteral | None:
    if isinstance(raw, str) and raw in _VALID_KINDS:
        return cast(UpdateKindLiteral, raw)
    return None


def _coerce_str_or_none(raw: Any) -> str | None:
    return raw if isinstance(raw, str) and raw else None


def _coerce_int_or_none(raw: Any) -> int | None:
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return None


def _build_status_view(raw: dict[str, Any], log_tail: str) -> UpdateStatusView:
    return UpdateStatusView(
        status=_coerce_status(raw.get("status")),
        current_version=_coerce_str_or_none(raw.get("current_version")),
        target_version=_coerce_str_or_none(raw.get("target_version")),
        update_kind=_coerce_kind(raw.get("update_kind")),
        started_at=_coerce_str_or_none(raw.get("started_at")),
        finished_at=_coerce_str_or_none(raw.get("finished_at")),
        pid=_coerce_int_or_none(raw.get("pid")),
        log_tail=log_tail,
        error_message=_coerce_str_or_none(raw.get("error_message")),
    )


def get_update_status(
    env: EnvSettings,
    *,
    current_version: str | None = None,
    log_tail_lines: int = DEFAULT_LOG_TAIL_LINES,
) -> UpdateStatusView:
    """Return persisted update job status and log tail, reconciling stale PIDs."""
    status_path = _status_file_path(env)
    log_tail = _read_log_tail(_log_file_path(env), max_lines=log_tail_lines)
    raw = _read_status_file(status_path)
    if raw is None:
        return UpdateStatusView(
            status="idle",
            current_version=current_version,
            log_tail=log_tail,
        )

    view = _build_status_view(raw, log_tail)
    if view.status in {"running", "restarting"} and not _is_pid_alive(view.pid):
        # Re-read once to avoid racing with a runner that just exited cleanly.
        refreshed = _read_status_file(status_path)
        if refreshed is not None:
            fresh_tail = _read_log_tail(_log_file_path(env), log_tail_lines)
            view = _build_status_view(refreshed, fresh_tail)
        if view.status in {"running", "restarting"}:
            reconciled_at = view.finished_at or _utc_now_iso()
            if (
                current_version is not None
                and view.target_version is not None
                and current_version == view.target_version
            ):
                reconciled_payload: dict[str, Any] = {
                    "status": "completed",
                    "current_version": current_version,
                    "target_version": view.target_version,
                    "update_kind": view.update_kind,
                    "started_at": view.started_at,
                    "finished_at": reconciled_at,
                    "pid": view.pid,
                    "error_message": None,
                }
            else:
                reconciled_payload = {
                    "status": "error",
                    "current_version": view.current_version or current_version,
                    "target_version": view.target_version,
                    "update_kind": view.update_kind,
                    "started_at": view.started_at,
                    "finished_at": reconciled_at,
                    "pid": view.pid,
                    "error_message": (
                        view.error_message
                        or "El proceso de actualización finalizó inesperadamente sin confirmar "
                        "la nueva versión."
                    ),
                }
            with contextlib.suppress(OSError):
                _write_status_file(status_path, reconciled_payload)
            view = _build_status_view(reconciled_payload, view.log_tail)

    return view


def check_for_updates(
    repo_root: Path,
    env: EnvSettings,
    *,
    remote: str = DEFAULT_REMOTE,
    branch: str = DEFAULT_BRANCH,
    fetch_timeout: float = DEFAULT_FETCH_TIMEOUT,
) -> UpdateCheckView:
    """Check installed vs remote version/commit and compute applicability without DB access."""
    checked_at = _utc_now_iso()
    current_version = get_project_version(repo_root / "pyproject.toml")
    current_full = _git_rev_parse(repo_root, "HEAD") or "unknown"
    current_short = current_full[:7]
    working_tree_clean = _is_working_tree_clean(repo_root)
    active_status = get_update_status(env, current_version=current_version)
    job_active = active_status.status in {"running", "restarting"}

    def _blocked_result(reason: str) -> UpdateCheckView:
        return UpdateCheckView(
            current_version=current_version,
            target_version=current_version,
            current_commit=current_short,
            target_commit=current_short,
            remote=remote,
            branch=branch,
            update_kind="none",
            update_available=False,
            working_tree_clean=working_tree_clean,
            can_apply=False,
            requires_major_confirm=False,
            block_reason=reason,
            changelog_notes="",
            checked_at=checked_at,
        )

    try:
        fetch_res = _run_git(repo_root, ["fetch", remote, branch], timeout=fetch_timeout)
    except subprocess.TimeoutExpired:
        return _blocked_result(
            f"Tiempo agotado al consultar el repositorio remoto ({remote}/{branch}). "
            "Verificá tu conexión a internet e intentá nuevamente."
        )
    except OSError as exc:
        return _blocked_result(
            f"No se pudo ejecutar git para consultar el repositorio remoto ({exc})."
        )

    if fetch_res.returncode != 0:
        detail = (fetch_res.stderr or fetch_res.stdout or "").strip().splitlines()
        hint = f" ({detail[-1]})" if detail else ""
        return _blocked_result(
            f"No se pudo conectar con el repositorio remoto {remote}/{branch}{hint}."
        )

    remote_ref = f"{remote}/{branch}"
    target_full = _git_rev_parse(repo_root, remote_ref)
    if target_full is None:
        return _blocked_result(f"No se encontró la referencia remota {remote_ref}.")
    target_short = target_full[:7]

    target_version, changelog_notes, remote_err = _read_remote_version_and_changelog(
        repo_root, remote_ref
    )
    if target_version is None:
        return _blocked_result(remote_err or f"No se pudo inspeccionar {remote_ref}.")

    try:
        update_kind: UpdateKindLiteral = classify_update(current_version, target_version)
    except ValueError as exc:
        return _blocked_result(f"No se pudo clasificar la versión remota ({exc}).")

    update_available = target_full != current_full and update_kind != "none"
    requires_major_confirm = update_available and update_kind == "major"

    block_reason: str | None = None
    if job_active:
        can_apply = False
        block_reason = "Ya hay una actualización en curso."
    elif not update_available:
        can_apply = False
        if target_full == current_full:
            block_reason = "Ya tenés la última versión disponible."
        else:
            block_reason = (
                f"La versión instalada (v{current_version}) es igual o más reciente que "
                f"{remote_ref} (v{target_version})."
            )
    elif not working_tree_clean:
        can_apply = False
        block_reason = (
            "Hay cambios locales sin guardar en archivos del proyecto. "
            "Guardalos o revertilos antes de actualizar."
        )
    else:
        can_apply = True

    return UpdateCheckView(
        current_version=current_version,
        target_version=target_version,
        current_commit=current_short,
        target_commit=target_short,
        remote=remote,
        branch=branch,
        update_kind=update_kind,
        update_available=update_available,
        working_tree_clean=working_tree_clean,
        can_apply=can_apply,
        requires_major_confirm=requires_major_confirm,
        block_reason=block_reason,
        changelog_notes=changelog_notes,
        checked_at=checked_at,
    )


def start_update_job(
    repo_root: Path,
    env: EnvSettings,
    *,
    allow_major: bool = False,
    remote: str = DEFAULT_REMOTE,
    branch: str = DEFAULT_BRANCH,
) -> UpdateStatusView:
    """Validate preconditions, acquire lock, and spawn a detached update runner."""
    installed_version = get_project_version(repo_root / "pyproject.toml")
    current_status = get_update_status(env, current_version=installed_version)
    if current_status.status in {"running", "restarting"}:
        msg = "Ya hay una actualización en curso. Esperá a que finalice antes de iniciar otra."
        raise UpdateConflictError(msg)

    check = check_for_updates(repo_root, env, remote=remote, branch=branch)
    if not check.update_available:
        raise UpdateBlockedError(
            check.block_reason or "No hay actualizaciones disponibles para aplicar."
        )
    if not check.can_apply:
        raise UpdateBlockedError(
            check.block_reason or "No se puede aplicar la actualización en este momento."
        )
    if check.update_kind == "major" and not allow_major:
        msg = (
            f"La versión v{check.target_version} es un salto MAJOR respecto de "
            f"v{check.current_version}. Confirmá la casilla MAJOR (allow_major=true) "
            "para continuar."
        )
        raise UpdateMajorRequiredError(msg)

    script_path = repo_root / "scripts" / "update.sh"
    if not script_path.is_file():
        msg = "No se encontró el script scripts/update.sh en el repositorio."
        raise UpdateBlockedError(msg)

    backups_dir = _backups_dir(env)
    backups_dir.mkdir(parents=True, exist_ok=True)
    status_file = _status_file_path(env)
    log_file = _log_file_path(env)
    started_at = _utc_now_iso()

    initial_log = (
        f"[update-ui] Iniciando actualización {check.update_kind.upper()} "
        f"(v{check.current_version} -> v{check.target_version})...\n"
    )
    log_file.write_text(initial_log, encoding="utf-8")

    payload: dict[str, Any] = {
        "status": "running",
        "current_version": check.current_version,
        "target_version": check.target_version,
        "update_kind": check.update_kind,
        "started_at": started_at,
        "finished_at": None,
        "pid": None,
        "error_message": None,
    }
    _write_status_file(status_file, payload)

    cmd: list[str] = [
        sys.executable,
        "-m",
        "app.backend.api.update_manager",
        "run-job",
        "--repo-root",
        str(repo_root),
        "--status-file",
        str(status_file),
        "--log-file",
        str(log_file),
        "--remote",
        remote,
        "--branch",
        branch,
        "--current-version",
        check.current_version,
        "--target-version",
        check.target_version,
        "--update-kind",
        check.update_kind,
    ]
    if allow_major:
        cmd.append("--allow-major")

    child_env = os.environ.copy()
    child_env["JOBHUNTER_DATA_DIR"] = str(env.jobhunter_data_dir)
    child_env["JOBHUNTER_DB_PATH"] = str(env.jobhunter_db_path)
    existing_py_path = child_env.get("PYTHONPATH", "")
    repo_str = str(repo_root)
    if repo_str not in existing_py_path.split(os.pathsep):
        child_env["PYTHONPATH"] = (
            f"{repo_str}{os.pathsep}{existing_py_path}" if existing_py_path else repo_str
        )

    proc = subprocess.Popen(
        cmd,
        cwd=str(repo_root),
        env=child_env,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )

    payload["pid"] = proc.pid
    _write_status_file(status_file, payload)
    return _build_status_view(payload, _read_log_tail(log_file))


def _line_signals_restart(line: str) -> bool:
    lowered = line.lower()
    return any(marker in lowered for marker in _RESTART_MARKERS)


def _extract_last_error_message(log_path: Path, returncode: int) -> str:
    tail = _read_log_tail(log_path, max_lines=200)
    for line in reversed(tail.splitlines()):
        stripped = line.strip()
        if stripped.startswith("ERROR:"):
            detail = stripped.removeprefix("ERROR:").strip()
            if detail:
                return detail
    return f"La actualización finalizó con código de salida {returncode}. Revisá el registro."


def run_update_job(
    *,
    repo_root: Path,
    status_file: Path,
    log_file: Path,
    remote: str = DEFAULT_REMOTE,
    branch: str = DEFAULT_BRANCH,
    current_version: str | None = None,
    target_version: str | None = None,
    update_kind: UpdateKindLiteral | None = None,
    allow_major: bool = False,
) -> int:
    """Execute scripts/update.sh while streaming logs and atomically updating status."""
    existing = _read_status_file(status_file) or {}
    started_at = _coerce_str_or_none(existing.get("started_at")) or _utc_now_iso()
    cur_ver = current_version or _coerce_str_or_none(existing.get("current_version"))
    tgt_ver = target_version or _coerce_str_or_none(existing.get("target_version"))
    kind = update_kind or _coerce_kind(existing.get("update_kind"))
    runner_pid = os.getpid()

    def _save(
        state: Literal["running", "restarting", "completed", "error"],
        *,
        finished_at: str | None = None,
        error_message: str | None = None,
    ) -> None:
        _write_status_file(
            status_file,
            {
                "status": state,
                "current_version": cur_ver,
                "target_version": tgt_ver,
                "update_kind": kind,
                "started_at": started_at,
                "finished_at": finished_at,
                "pid": runner_pid,
                "error_message": error_message,
            },
        )

    log_file.parent.mkdir(parents=True, exist_ok=True)
    current_state: Literal["running", "restarting"] = "running"
    _save("running")

    script_path = repo_root / "scripts" / "update.sh"
    if not script_path.is_file():
        err_msg = "No se encontró scripts/update.sh en el repositorio."
        with log_file.open("a", encoding="utf-8") as handle:
            handle.write(f"ERROR: {err_msg}\n")
        _save("error", finished_at=_utc_now_iso(), error_message=err_msg)
        return 1

    cmd = ["bash", str(script_path), "--yes", "--remote", remote, "--branch", branch]
    if allow_major:
        cmd.append("--allow-major")

    try:
        with log_file.open("a", encoding="utf-8") as log_handle:
            proc = subprocess.Popen(
                cmd,
                cwd=str(repo_root),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                log_handle.write(line)
                log_handle.flush()
                if current_state == "running" and _line_signals_restart(line):
                    current_state = "restarting"
                    _save("restarting")
            returncode = proc.wait()
    except Exception as exc:  # noqa: BLE001
        err_msg = f"Error interno al ejecutar el actualizador: {exc}"
        with contextlib.suppress(OSError), log_file.open("a", encoding="utf-8") as handle:
            handle.write(f"ERROR: {err_msg}\n")
        _save("error", finished_at=_utc_now_iso(), error_message=err_msg)
        return 1

    finished_at = _utc_now_iso()
    if returncode == 0:
        _save("completed", finished_at=finished_at, error_message=None)
        return 0

    err_msg = _extract_last_error_message(log_file, returncode)
    _save("error", finished_at=finished_at, error_message=err_msg)
    return returncode


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.backend.api.update_manager",
        description="Detached runner for job-hunter 1-click updates.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run_cmd = sub.add_parser("run-job", help="Run scripts/update.sh and persist status/logs.")
    run_cmd.add_argument("--repo-root", type=Path, required=True)
    run_cmd.add_argument("--status-file", type=Path, required=True)
    run_cmd.add_argument("--log-file", type=Path, required=True)
    run_cmd.add_argument("--remote", default=DEFAULT_REMOTE)
    run_cmd.add_argument("--branch", default=DEFAULT_BRANCH)
    run_cmd.add_argument("--current-version", default=None)
    run_cmd.add_argument("--target-version", default=None)
    run_cmd.add_argument(
        "--update-kind",
        choices=("none", "patch", "minor", "major"),
        default=None,
    )
    run_cmd.add_argument("--allow-major", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "run-job":
        return run_update_job(
            repo_root=args.repo_root,
            status_file=args.status_file,
            log_file=args.log_file,
            remote=args.remote,
            branch=args.branch,
            current_version=args.current_version,
            target_version=args.target_version,
            update_kind=args.update_kind,
            allow_major=args.allow_major,
        )
    return 2


if __name__ == "__main__":
    sys.exit(main())
