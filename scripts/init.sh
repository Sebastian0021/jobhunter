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

# 4. Pre-calentar caché aislada de Typst dentro de .venv para render PDF 100% offline
TYPST_ISOLATED_CACHE="$REPO_ROOT/.venv/share/typst-cache"
if [[ ! -d "$TYPST_ISOLATED_CACHE/typst/packages/preview" ]]; then
  echo "[init] Pre-calentando paquetes Typst en .venv/share/typst-cache..."
  mkdir -p "$TYPST_ISOLATED_CACHE"
  XDG_CACHE_HOME="$TYPST_ISOLATED_CACHE" uv run --no-sync python -c '
import subprocess, sys, tempfile
from pathlib import Path
with tempfile.TemporaryDirectory() as td:
    p = Path(td) / "warmup.yaml"
    p.write_text("cv:\n  name: Warmup\n  sections:\n    summary:\n      - Warmup.\n", encoding="utf-8")
    rcbin = Path(sys.executable).with_name("rendercv")
    subprocess.run([str(rcbin), "render", str(p), "-nomd", "-nohtml", "-nopng", "-q"], check=True, cwd=td)
'
fi

# 5. Smoke test básico de ambos runtimes
echo "[init] Ejecutando smoke test Python..."
uv run --no-sync python -c "import fastapi, pydantic, pydantic_settings, rendercv, yaml; print('[init] python-ok')"

echo "[init] Ejecutando smoke test TypeScript..."
pnpm --dir app/frontend exec tsc --noEmit

echo "[init] Entorno verificado correctamente."
exit 0
