import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


def _clean_git_env() -> dict[str, str]:
    """Strip inherited GIT_* variables so nested git tests work inside pre-commit hooks."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _init_temp_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    env = _clean_git_env()
    subprocess.run(
        ["git", "init", "-b", "main"], cwd=repo, env=env, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.test"], cwd=repo, env=env, check=True
    )
    subprocess.run(["git", "config", "user.name", "Test Runner"], cwd=repo, env=env, check=True)

    scripts_dir = repo / "scripts"
    scripts_dir.mkdir()
    shutil.copy2(REPO_ROOT / "scripts" / "install-hooks.sh", scripts_dir / "install-hooks.sh")

    # Stub check.sh that passes so pre-commit failure proves hook blocking itself
    stub_check = scripts_dir / "check.sh"
    stub_check.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    stub_check.chmod(stub_check.stat().st_mode | stat.S_IEXEC)

    subprocess.run(
        ["./scripts/install-hooks.sh"], cwd=repo, env=env, check=True, capture_output=True
    )
    return repo


@pytest.mark.parametrize(
    "forbidden_relpath",
    [
        ".env",
        ".env.local",
        "data/jobs.sqlite",
        "data/config.yaml",
        "data/profiles/master_facts.yaml",
    ],
)
def test_pre_commit_blocks_user_paths_and_env(tmp_path: Path, forbidden_relpath: str) -> None:
    repo = _init_temp_repo(tmp_path)
    env = _clean_git_env()
    target = repo / forbidden_relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("sensitive-placeholder\n", encoding="utf-8")

    subprocess.run(["git", "add", "-f", forbidden_relpath], cwd=repo, env=env, check=True)
    result = subprocess.run(
        ["git", "commit", "-m", "should fail"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "ERROR [pre-commit]" in result.stderr


@pytest.mark.parametrize(
    "allowed_relpath",
    [".env.example", "app/examples/config.yaml.example"],
)
def test_pre_commit_allows_example_templates(tmp_path: Path, allowed_relpath: str) -> None:
    repo = _init_temp_repo(tmp_path)
    env = _clean_git_env()
    target = repo / allowed_relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("schema_version: 1\n", encoding="utf-8")

    subprocess.run(["git", "add", allowed_relpath], cwd=repo, env=env, check=True)
    result = subprocess.run(
        ["git", "commit", "-m", "allow template"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
