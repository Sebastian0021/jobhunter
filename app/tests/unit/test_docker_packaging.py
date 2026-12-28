from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_dockerignore_excludes_user_paths_caches_and_local_harness() -> None:
    dockerignore = REPO_ROOT / ".dockerignore"
    assert dockerignore.is_file(), ".dockerignore must exist at repo root"
    lines = {
        line.strip()
        for line in dockerignore.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    required_patterns = {
        ".git",
        ".env",
        ".env.*",
        "data/",
        ".venv/",
        "app/frontend/node_modules/",
        "app/frontend/dist/",
        "AGENTS.md",
        "CLAUDE.md",
        "PLAYBOOK.md",
        "progress.md",
        "opencode.jsonc",
        "skills-lock.json",
        ".agents/",
        "docs/",
        "plans/",
    }
    missing = required_patterns - lines
    assert not missing, f".dockerignore missing required exclusions: {sorted(missing)}"


def test_dockerfile_is_multistage_offline_typst_non_root_and_compliant() -> None:
    dockerfile = REPO_ROOT / "Dockerfile"
    assert dockerfile.is_file(), "Dockerfile must exist at repo root"
    text = dockerfile.read_text(encoding="utf-8")
    lower = text.lower()

    for expected in (
        "AS frontend-builder",
        "AS python-builder",
        "AS runtime",
        "pnpm install --frozen-lockfile",
        "pnpm run build",
        "uv sync --frozen --no-dev",
        "typst-cache",
        "rendercv",
        "USER jobhunter",
        "HEALTHCHECK",
        "/health",
        "EXPOSE 8000",
        "app.backend.api.main:app",
    ):
        assert expected in text, f"Dockerfile missing required directive/step: {expected!r}"

    for forbidden in ("playwright", "chromium", "weasyprint", "agy "):
        assert forbidden not in lower, f"Dockerfile contains forbidden tool: {forbidden!r}"


def test_docker_compose_defines_app_and_uptime_kuma_v2_safely() -> None:
    compose_path = REPO_ROOT / "docker-compose.yml"
    assert compose_path.is_file(), "docker-compose.yml must exist at repo root"
    raw_text = compose_path.read_text(encoding="utf-8")
    assert "http://job-hunter:8000/health/scrapers?strict=true" in raw_text

    parsed = yaml.safe_load(raw_text)
    assert isinstance(parsed, dict)
    services = parsed.get("services")
    assert isinstance(services, dict)
    assert "job-hunter" in services
    assert "uptime-kuma" in services

    app_svc = services["job-hunter"]
    assert "./data:/app/data" in app_svc.get("volumes", [])
    app_ports = [str(p) for p in app_svc.get("ports", [])]
    assert any("127.0.0.1" in p and ":8000" in p for p in app_ports)
    assert "healthcheck" in app_svc

    env_file = app_svc.get("env_file")
    assert env_file is not None
    if isinstance(env_file, list):
        assert any(
            (isinstance(entry, dict) and entry.get("path") == ".env") or entry == ".env"
            for entry in env_file
        )
    else:
        assert env_file == ".env"

    kuma_svc = services["uptime-kuma"]
    assert kuma_svc.get("image") == "louislam/uptime-kuma:2"
    kuma_ports = [str(p) for p in kuma_svc.get("ports", [])]
    assert any("127.0.0.1" in p and ":3001" in p for p in kuma_ports)
    depends_on = kuma_svc.get("depends_on", {})
    assert isinstance(depends_on, dict)
    assert depends_on.get("job-hunter", {}).get("condition") == "service_healthy"

    volumes = parsed.get("volumes", {})
    assert isinstance(volumes, dict)
    assert "uptime-kuma-data" in volumes


def test_docker_compose_config_validates_with_cli_when_available() -> None:
    if shutil.which("docker") is None:
        return
    probe = subprocess.run(
        ["docker", "compose", "version"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0:
        return

    res = subprocess.run(
        ["docker", "compose", "-f", str(REPO_ROOT / "docker-compose.yml"), "config", "-q"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
