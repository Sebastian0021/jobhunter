#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# scripts/init.sh — Arranque idempotente del entorno aislado y smoke test
# ==============================================================================

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [[ -z "${UV_CACHE_DIR:-}" && ! -w "${HOME:-/nonexistent}/.cache" ]]; then
  export UV_CACHE_DIR="/tmp/jobhunter-uv-cache"
fi

echo "[init] Repositorio: $REPO_ROOT"

# 1. Preparar .env local desde .env.example (sin sobreescribir .env existente)
if [[ -f ".env.example" && ! -f ".env" ]]; then
  cp .env.example .env
  echo "[init] Creado .env desde .env.example — completá tus valores locales."
fi

# 2. Preparar estructura local de USER_PATHS (ignorada por Git)
mkdir -p data/profiles/tracks

# 3. Sincronizar entornos aislados dentro del repo
if [[ ! -d ".venv" ]]; then
  echo "[init] Creando entorno Python aislado (.venv) con uv..."
  uv sync --dev
else
  echo "[init] Entorno Python .venv detectado (usá 'uv sync --dev' para actualizar)."
fi

if [[ ! -d "app/frontend/node_modules" ]]; then
  echo "[init] Instalando dependencias aisladas de frontend con pnpm..."
  pnpm --dir app/frontend install --frozen-lockfile
else
  echo "[init] Dependencias app/frontend/node_modules detectadas."
fi

# 4. Smoke test básico de ambos runtimes
echo "[init] Ejecutando smoke test Python..."
uv run --no-sync python -c "import fastapi, pydantic, pydantic_settings, yaml; print('[init] python-ok')"

echo "[init] Ejecutando smoke test TypeScript..."
pnpm --dir app/frontend exec tsc --noEmit

echo "[init] Entorno verificado correctamente."
exit 0
