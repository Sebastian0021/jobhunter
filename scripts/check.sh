#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# scripts/check.sh — Gate determinista de calidad (orden ascendente de costo)
# ==============================================================================

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [[ -z "${UV_CACHE_DIR:-}" && ! -w "${HOME:-/nonexistent}/.cache" ]]; then
  export UV_CACHE_DIR="/tmp/jobhunter-uv-cache"
fi

echo "==> [1/6] Bloqueo de data/, .env y secretos"
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  TRACKED_AND_STAGED="$(
    { git ls-files; git diff --cached --name-only --diff-filter=ACMR; } | sort -u
  )"

  FORBIDDEN_ENV="$(
    printf '%s\n' "$TRACKED_AND_STAGED" \
      | grep -E '(^|/)\.env(\..+)?$' \
      | grep -vE '(^|/)\.env\.example$' || true
  )"
  if [[ -n "$FORBIDDEN_ENV" ]]; then
    echo "ERROR: Se detectaron archivos .env sensibles en git:" >&2
    echo "$FORBIDDEN_ENV" >&2
    exit 1
  fi

  FORBIDDEN_DATA="$(
    printf '%s\n' "$TRACKED_AND_STAGED" \
      | grep -E '(^|/)(data|private|secrets|\.worktrees|\.staging-data)/' || true
  )"
  if [[ -n "$FORBIDDEN_DATA" ]]; then
    echo "ERROR: Se detectaron rutas de USER_PATHS (data/, private/, secrets/, .staging-data/) en git:" >&2
    echo "$FORBIDDEN_DATA" >&2
    exit 1
  fi

  # Escáner determinista básico de claves privadas / credenciales hardcodeadas
  SECRET_HITS="$(
    git grep -nI -E '(BEGIN (RSA|EC|OPENSSH|PGP|DSA) PRIVATE KEY|AKIA[0-9A-Z]{16})' -- ':!scripts/check.sh' || true
  )"
  if [[ -n "$SECRET_HITS" ]]; then
    echo "ERROR: Posibles secretos detectados en archivos versionados:" >&2
    echo "$SECRET_HITS" >&2
    exit 1
  fi
fi

echo "==> [2/6] Sintaxis de scripts shell y consistencia SemVer / CHANGELOG"
bash -n scripts/*.sh
PROJECT_VERSION="$(uv run --no-sync python -m app.shared.update_verify version)"
CHANGELOG_NOTES="$(uv run --no-sync python -m app.shared.update_verify notes CHANGELOG.md "$PROJECT_VERSION")"
if [[ -z "$CHANGELOG_NOTES" ]]; then
  echo "ERROR: CHANGELOG.md no tiene una sección no vacía para la versión $PROJECT_VERSION de pyproject.toml." >&2
  exit 1
fi

echo "==> [3/6] Lint y formato Python (ruff)"
uv run --no-sync ruff check app/
uv run --no-sync ruff format --check app/

echo "==> [4/6] Typecheck TypeScript (tsc) + contratos OpenAPI sincronizados"
./scripts/generate-openapi-types.sh --check
pnpm --dir app/frontend exec tsc --noEmit

echo "==> [5/6] Chequeo DRY (jscpd)"
pnpm --dir app/frontend exec jscpd \
  --silent \
  --threshold 5 \
  --format "python,typescript,tsx,javascript,jsx" \
  --ignore "**/node_modules/**,**/.venv/**,**/dist/**,**/data/**,**/.git/**,**/examples/**" \
  "$REPO_ROOT/app"

echo "==> [6/6] Tests rápidos (pytest)"
uv run --no-sync pytest

echo "OK: scripts/check.sh finalizó con exit 0."
exit 0
