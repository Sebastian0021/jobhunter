"""Offline unit and API tests for 1-click dashboard updates (/api/system/updates/*)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.backend.api.main import create_app
from app.backend.api.update_manager import (
    LOG_FILENAME,
    STATUS_FILENAME,
)
from app.backend.api.update_manager import main as update_manager_cli_main
from app.tests.api_env import build_api_test_env

SAMPLE_CHANGELOG = """# Changelog

## [1.0.0] - 2027-01-15

### Cambios importantes

- Nueva arquitectura de proveedores IA nativos.

## [0.10.0] - 2026-12-31

### Agregado

- Botón de actualizaciones en 1 click desde el Dashboard.
- Zonas inteligentes atómicas (`caba`, `gba`, `remoto-argentina`).

## [0.9.1] - 2026-12-30

### Corregido

- Ajuste en el prefiltro léxico de ubicaciones.
"""


def _write_pyproject(path: Path, version: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'[project]\nname = "job-hunter"\nversion = "{version}"\n',
        encoding="utf-8",
    )


def _setup_fake_repo(tmp_path: Path, installed_version: str = "0.9.0") -> tuple[Path, Path]:
    repo_root = tmp_path / "repo"
    repo_root.mkdir(parents=True, exist_ok=True)
    _write_pyproject(repo_root / "pyproject.toml", installed_version)
    (repo_root / "CHANGELOG.md").write_text(SAMPLE_CHANGELOG, encoding="utf-8")
    scripts_dir = repo_root / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    update_sh = scripts_dir / "update.sh"
    update_sh.write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    update_sh.chmod(0o755)
    return repo_root, update_sh


def _make_git_runner(
    *,
    current_commit: str = "1111111111111111111111111111111111111111",
    target_commit: str = "2222222222222222222222222222222222222222",
    remote_version: str = "0.9.1",
    remote_changelog: str = SAMPLE_CHANGELOG,
    dirty_unstaged: bool = False,
    dirty_staged: bool = False,
    fetch_error: str | None = None,
    fetch_timeout: bool = False,
) -> Any:
    remote_pyproject = f'[project]\nname = "job-hunter"\nversion = "{remote_version}"\n'

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert cmd[0] == "git"
        args = cmd[1:]
        if args == ["diff", "--quiet"]:
            return subprocess.CompletedProcess(cmd, 1 if dirty_unstaged else 0, "", "")
        if args == ["diff", "--cached", "--quiet"]:
            return subprocess.CompletedProcess(cmd, 1 if dirty_staged else 0, "", "")
        if args == ["rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, f"{current_commit}\n", "")
        if args[:1] == ["fetch"]:
            if fetch_timeout:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 20.0))
            if fetch_error is not None:
                return subprocess.CompletedProcess(cmd, 128, "", fetch_error)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if args[:1] == ["rev-parse"] and len(args) == 2:
            return subprocess.CompletedProcess(cmd, 0, f"{target_commit}\n", "")
        if args[:1] == ["show"] and args[1].endswith(":pyproject.toml"):
            return subprocess.CompletedProcess(cmd, 0, remote_pyproject, "")
        if args[:1] == ["show"] and args[1].endswith(":CHANGELOG.md"):
            return subprocess.CompletedProcess(cmd, 0, remote_changelog, "")
        msg = f"Unexpected git command in test: {cmd!r}"
        raise AssertionError(msg)

    return fake_run


# ---------------------------------------------------------------------------
# GET /api/system/updates/check
# ---------------------------------------------------------------------------


def test_check_updates_up_to_date(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = build_api_test_env(tmp_path / "env", with_profiles=False)
    repo_root, _ = _setup_fake_repo(tmp_path, installed_version="0.9.0")
    same_sha = "aaaaaaa111111111111111111111111111111111"
    monkeypatch.setattr(
        "app.backend.api.update_manager.subprocess.run",
        _make_git_runner(
            current_commit=same_sha,
            target_commit=same_sha,
            remote_version="0.9.0",
        ),
    )

    client = TestClient(create_app(env, repo_root=repo_root))
    resp = client.get("/api/system/updates/check")

    assert resp.status_code == 200
    body = resp.json()
    assert body["current_version"] == "0.9.0"
    assert body["target_version"] == "0.9.0"
    assert body["current_commit"] == same_sha[:7]
    assert body["target_commit"] == same_sha[:7]
    assert body["update_kind"] == "none"
    assert body["update_available"] is False
    assert body["working_tree_clean"] is True
    assert body["can_apply"] is False
    assert body["requires_major_confirm"] is False
    assert body["block_reason"]


def test_check_updates_patch_and_minor_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_api_test_env(tmp_path / "env", with_profiles=False)
    repo_root, _ = _setup_fake_repo(tmp_path, installed_version="0.9.0")

    monkeypatch.setattr(
        "app.backend.api.update_manager.subprocess.run",
        _make_git_runner(remote_version="0.9.1"),
    )
    client = TestClient(create_app(env, repo_root=repo_root))
    patch_resp = client.get("/api/system/updates/check")
    assert patch_resp.status_code == 200
    patch_body = patch_resp.json()
    assert patch_body["update_kind"] == "patch"
    assert patch_body["update_available"] is True
    assert patch_body["can_apply"] is True
    assert patch_body["requires_major_confirm"] is False
    assert patch_body["block_reason"] is None
    assert "Ajuste en el prefiltro léxico" in patch_body["changelog_notes"]

    monkeypatch.setattr(
        "app.backend.api.update_manager.subprocess.run",
        _make_git_runner(remote_version="0.10.0"),
    )
    minor_resp = client.get("/api/system/updates/check")
    assert minor_resp.status_code == 200
    minor_body = minor_resp.json()
    assert minor_body["update_kind"] == "minor"
    assert minor_body["update_available"] is True
    assert minor_body["can_apply"] is True
    assert minor_body["requires_major_confirm"] is False
    assert "Botón de actualizaciones en 1 click" in minor_body["changelog_notes"]


def test_check_updates_major_requires_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_api_test_env(tmp_path / "env", with_profiles=False)
    repo_root, _ = _setup_fake_repo(tmp_path, installed_version="0.10.0")
    monkeypatch.setattr(
        "app.backend.api.update_manager.subprocess.run",
        _make_git_runner(remote_version="1.0.0"),
    )

    client = TestClient(create_app(env, repo_root=repo_root))
    resp = client.get("/api/system/updates/check")

    assert resp.status_code == 200
    body = resp.json()
    assert body["update_kind"] == "major"
    assert body["update_available"] is True
    assert body["can_apply"] is True
    assert body["requires_major_confirm"] is True
    assert "proveedores IA nativos" in body["changelog_notes"]


def test_check_updates_blocks_dirty_working_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_api_test_env(tmp_path / "env", with_profiles=False)
    repo_root, _ = _setup_fake_repo(tmp_path, installed_version="0.9.0")
    monkeypatch.setattr(
        "app.backend.api.update_manager.subprocess.run",
        _make_git_runner(remote_version="0.10.0", dirty_unstaged=True),
    )

    client = TestClient(create_app(env, repo_root=repo_root))
    resp = client.get("/api/system/updates/check")

    assert resp.status_code == 200
    body = resp.json()
    assert body["update_available"] is True
    assert body["working_tree_clean"] is False
    assert body["can_apply"] is False
    assert body["block_reason"]
    assert "cambios locales" in body["block_reason"].lower()


def test_check_updates_handles_offline_git_fetch_gracefully(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_api_test_env(tmp_path / "env", with_profiles=False)
    repo_root, _ = _setup_fake_repo(tmp_path, installed_version="0.9.0")
    monkeypatch.setattr(
        "app.backend.api.update_manager.subprocess.run",
        _make_git_runner(
            fetch_error=("fatal: unable to access 'https://github.com/...': Could not resolve host")
        ),
    )

    client = TestClient(create_app(env, repo_root=repo_root))
    resp = client.get("/api/system/updates/check")

    assert resp.status_code == 200
    body = resp.json()
    assert body["update_available"] is False
    assert body["can_apply"] is False
    assert body["update_kind"] == "none"
    assert body["block_reason"]
    assert "remoto" in body["block_reason"].lower() or "conexión" in body["block_reason"].lower()

    monkeypatch.setattr(
        "app.backend.api.update_manager.subprocess.run",
        _make_git_runner(fetch_timeout=True),
    )
    timeout_resp = client.get("/api/system/updates/check")
    assert timeout_resp.status_code == 200
    timeout_body = timeout_resp.json()
    assert timeout_body["can_apply"] is False
    assert "tiempo agotado" in (timeout_body["block_reason"] or "").lower()


def test_apply_update_returns_409_when_dirty_working_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_api_test_env(tmp_path / "env", with_profiles=False)
    repo_root, _ = _setup_fake_repo(tmp_path, installed_version="0.9.0")
    monkeypatch.setattr(
        "app.backend.api.update_manager.subprocess.run",
        _make_git_runner(remote_version="0.10.0", dirty_staged=True),
    )

    client = TestClient(create_app(env, repo_root=repo_root))
    resp = client.post("/api/system/updates/apply", json={"allow_major": False})
    assert resp.status_code == 409
    assert "cambios locales" in resp.json()["detail"].lower()


# ---------------------------------------------------------------------------
# POST /api/system/updates/apply
# ---------------------------------------------------------------------------


def test_apply_update_spawns_detached_runner_and_persists_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_api_test_env(tmp_path / "env", with_profiles=False)
    repo_root, _ = _setup_fake_repo(tmp_path, installed_version="0.9.0")
    monkeypatch.setattr(
        "app.backend.api.update_manager.subprocess.run",
        _make_git_runner(remote_version="0.10.0"),
    )

    fake_proc = MagicMock()
    fake_proc.pid = 424242
    popen_mock = MagicMock(return_value=fake_proc)
    monkeypatch.setattr("app.backend.api.update_manager.subprocess.Popen", popen_mock)

    client = TestClient(create_app(env, repo_root=repo_root))
    resp = client.post("/api/system/updates/apply", json={"allow_major": False})

    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "running"
    assert body["current_version"] == "0.9.0"
    assert body["target_version"] == "0.10.0"
    assert body["update_kind"] == "minor"
    assert body["pid"] == 424242
    assert body["started_at"] is not None
    assert body["finished_at"] is None

    assert popen_mock.call_count == 1
    popen_args, popen_kwargs = popen_mock.call_args
    cmd = popen_args[0]
    assert cmd[:4] == [sys.executable, "-m", "app.backend.api.update_manager", "run-job"]
    assert "--allow-major" not in cmd
    assert popen_kwargs["start_new_session"] is True
    assert popen_kwargs["stdin"] is subprocess.DEVNULL
    assert popen_kwargs["stdout"] is subprocess.DEVNULL
    assert popen_kwargs["stderr"] is subprocess.DEVNULL
    assert popen_kwargs["close_fds"] is True

    backups_dir = env.jobhunter_data_dir / "backups"
    assert (backups_dir / STATUS_FILENAME).is_file()
    assert (backups_dir / LOG_FILENAME).is_file()


def test_apply_update_returns_409_when_job_already_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_api_test_env(tmp_path / "env", with_profiles=False)
    repo_root, _ = _setup_fake_repo(tmp_path, installed_version="0.9.0")
    backups_dir = env.jobhunter_data_dir / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    (backups_dir / STATUS_FILENAME).write_text(
        json.dumps(
            {
                "status": "running",
                "current_version": "0.9.0",
                "target_version": "0.10.0",
                "update_kind": "minor",
                "started_at": "2026-12-31T18:00:00Z",
                "finished_at": None,
                "pid": os.getpid(),
                "error_message": None,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("app.backend.api.update_manager._is_pid_alive", lambda _pid: True)

    client = TestClient(create_app(env, repo_root=repo_root))
    resp = client.post("/api/system/updates/apply", json={"allow_major": False})

    assert resp.status_code == 409
    assert "en curso" in resp.json()["detail"].lower()


def test_apply_update_major_requires_allow_major_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_api_test_env(tmp_path / "env", with_profiles=False)
    repo_root, _ = _setup_fake_repo(tmp_path, installed_version="0.10.0")
    monkeypatch.setattr(
        "app.backend.api.update_manager.subprocess.run",
        _make_git_runner(remote_version="1.0.0"),
    )

    fake_proc = MagicMock()
    fake_proc.pid = 515151
    popen_mock = MagicMock(return_value=fake_proc)
    monkeypatch.setattr("app.backend.api.update_manager.subprocess.Popen", popen_mock)

    client = TestClient(create_app(env, repo_root=repo_root))

    blocked = client.post("/api/system/updates/apply", json={"allow_major": False})
    assert blocked.status_code == 400
    detail_lower = blocked.json()["detail"].lower()
    assert "allow_major" in detail_lower or "major" in detail_lower
    assert popen_mock.call_count == 0

    allowed = client.post("/api/system/updates/apply", json={"allow_major": True})
    assert allowed.status_code == 202
    assert allowed.json()["update_kind"] == "major"
    assert popen_mock.call_count == 1
    assert "--allow-major" in popen_mock.call_args[0][0]


# ---------------------------------------------------------------------------
# GET /api/system/updates/status
# ---------------------------------------------------------------------------


def test_status_returns_idle_when_missing(tmp_path: Path) -> None:
    env = build_api_test_env(tmp_path / "env", with_profiles=False)
    repo_root, _ = _setup_fake_repo(tmp_path, installed_version="0.9.0")

    client = TestClient(create_app(env, repo_root=repo_root))
    resp = client.get("/api/system/updates/status")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "idle"
    assert body["current_version"] == "0.9.0"
    assert body["target_version"] is None
    assert body["log_tail"] == ""
    assert body["error_message"] is None


def test_status_truncates_log_tail_and_reconciles_dead_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_api_test_env(tmp_path / "env", with_profiles=False)
    repo_root, _ = _setup_fake_repo(tmp_path, installed_version="0.10.0")
    backups_dir = env.jobhunter_data_dir / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)

    lines = [f"[update] linea-{i}" for i in range(1, 121)]
    (backups_dir / LOG_FILENAME).write_text("\n".join(lines) + "\n", encoding="utf-8")
    (backups_dir / STATUS_FILENAME).write_text(
        json.dumps(
            {
                "status": "restarting",
                "current_version": "0.9.0",
                "target_version": "0.10.0",
                "update_kind": "minor",
                "started_at": "2026-12-31T18:00:00Z",
                "finished_at": None,
                "pid": 999999,
                "error_message": None,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("app.backend.api.update_manager._is_pid_alive", lambda _pid: False)

    client = TestClient(create_app(env, repo_root=repo_root))
    resp = client.get("/api/system/updates/status")

    assert resp.status_code == 200
    body = resp.json()
    # Installed version already matches target_version -> reconciled to completed
    assert body["status"] == "completed"
    assert body["finished_at"] is not None
    assert body["error_message"] is None
    tail_lines = body["log_tail"].splitlines()
    assert len(tail_lines) == 80
    assert tail_lines[0] == "[update] linea-41"
    assert tail_lines[-1] == "[update] linea-120"


def test_status_reconciles_dead_pid_to_error_when_version_did_not_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_api_test_env(tmp_path / "env", with_profiles=False)
    repo_root, _ = _setup_fake_repo(tmp_path, installed_version="0.9.0")
    backups_dir = env.jobhunter_data_dir / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    (backups_dir / STATUS_FILENAME).write_text(
        json.dumps(
            {
                "status": "running",
                "current_version": "0.9.0",
                "target_version": "0.10.0",
                "update_kind": "minor",
                "started_at": "2026-12-31T18:00:00Z",
                "finished_at": None,
                "pid": 999999,
                "error_message": None,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("app.backend.api.update_manager._is_pid_alive", lambda _pid: False)

    client = TestClient(create_app(env, repo_root=repo_root))
    resp = client.get("/api/system/updates/status")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "error"
    assert body["finished_at"] is not None
    assert body["error_message"]
    assert "inesperadamente" in body["error_message"].lower()


# ---------------------------------------------------------------------------
# Runner CLI (run-job) transitions & log streaming
# ---------------------------------------------------------------------------


def test_run_job_cli_transitions_running_to_restarting_to_completed(tmp_path: Path) -> None:
    repo_root, update_sh = _setup_fake_repo(tmp_path, installed_version="0.9.0")
    status_file = tmp_path / "backups" / STATUS_FILENAME
    log_file = tmp_path / "backups" / LOG_FILENAME
    observed_statuses: list[str] = []

    update_sh.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'echo "[update] Aplicando git pull..."\n'
        'echo "[update] Reiniciando servicio uvicorn..."\n'
        'echo "[update] OK: Actualización completada."\n',
        encoding="utf-8",
    )
    update_sh.chmod(0o755)

    # Wrap _atomic_write_json via CLI helper directly to observe intermediate restarting status
    from app.backend.api import update_manager

    original_write = update_manager._write_status_file

    def spy_write(path: Path, payload: dict[str, Any]) -> None:
        observed_statuses.append(str(payload.get("status")))
        original_write(path, payload)

    update_manager._write_status_file = spy_write  # type: ignore[assignment]
    try:
        rc = update_manager_cli_main(
            [
                "run-job",
                "--repo-root",
                str(repo_root),
                "--status-file",
                str(status_file),
                "--log-file",
                str(log_file),
                "--remote",
                "origin",
                "--branch",
                "main",
                "--current-version",
                "0.9.0",
                "--target-version",
                "0.10.0",
                "--update-kind",
                "minor",
            ]
        )
    finally:
        update_manager._write_status_file = original_write  # type: ignore[assignment]

    assert rc == 0
    assert "running" in observed_statuses
    assert "restarting" in observed_statuses
    assert observed_statuses[-1] == "completed"

    final_state = json.loads(status_file.read_text(encoding="utf-8"))
    assert final_state["status"] == "completed"
    assert final_state["error_message"] is None
    assert final_state["finished_at"] is not None
    log_text = log_file.read_text(encoding="utf-8")
    assert "Reiniciando servicio uvicorn" in log_text
    assert "Actualización completada" in log_text


def test_run_job_cli_records_error_and_extracts_error_line(tmp_path: Path) -> None:
    repo_root, update_sh = _setup_fake_repo(tmp_path, installed_version="0.9.0")
    status_file = tmp_path / "backups" / STATUS_FILENAME
    log_file = tmp_path / "backups" / LOG_FILENAME

    update_sh.write_text(
        "#!/usr/bin/env bash\n"
        'echo "[update] Paso 1"\n'
        'echo "ERROR: La verificación post-update detectó un problema." >&2\n'
        "exit 1\n",
        encoding="utf-8",
    )
    update_sh.chmod(0o755)

    rc = update_manager_cli_main(
        [
            "run-job",
            "--repo-root",
            str(repo_root),
            "--status-file",
            str(status_file),
            "--log-file",
            str(log_file),
            "--remote",
            "origin",
            "--branch",
            "main",
            "--current-version",
            "0.9.0",
            "--target-version",
            "0.10.0",
            "--update-kind",
            "minor",
        ]
    )

    assert rc == 1
    final_state = json.loads(status_file.read_text(encoding="utf-8"))
    assert final_state["status"] == "error"
    assert final_state["finished_at"] is not None
    assert "verificación post-update" in final_state["error_message"]
