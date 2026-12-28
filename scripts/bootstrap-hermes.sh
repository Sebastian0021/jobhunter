#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# scripts/bootstrap-hermes.sh — Integración idempotente de job-hunter con Hermes
# Registra skills en $HERMES_HOME/skills/, genera manifiestos de cron y gateway
# en data/hermes/ y verifica el estado del entorno sin sobrescribir .env ni data/.
# ==============================================================================

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

HERMES_HOME_DIR="${HERMES_HOME:-$HOME/.hermes}"
DASHBOARD_URL="${JOBHUNTER_DASHBOARD_URL:-http://localhost:8000}"
SKILL_MODE="copy"
SKIP_FRONTEND_BUILD=0
APPLY_CRONS=0
USE_DOCKER=0
ENV_FILE_ARGS=()

if [[ -n "${JOBHUNTER_ENV_FILE:-}" ]]; then
  ENV_FILE_ARGS=(--env-file "$JOBHUNTER_ENV_FILE")
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --copy-skills)
      SKILL_MODE="copy"
      shift
      ;;
    --symlink-skills)
      SKILL_MODE="symlink"
      shift
      ;;
    --skip-frontend-build)
      SKIP_FRONTEND_BUILD=1
      shift
      ;;
    --apply-crons)
      APPLY_CRONS=1
      shift
      ;;
    --docker)
      USE_DOCKER=1
      SKIP_FRONTEND_BUILD=1
      shift
      ;;
    --dashboard-url)
      DASHBOARD_URL="$2"
      shift 2
      ;;
    --hermes-home)
      HERMES_HOME_DIR="$2"
      shift 2
      ;;
    *)
      echo "Uso: $0 [--copy-skills|--symlink-skills] [--skip-frontend-build] [--apply-crons] [--docker] [--dashboard-url URL] [--hermes-home DIR]" >&2
      exit 1
      ;;
  esac
done

PYTHON_BIN="$REPO_ROOT/.venv/bin/python"
if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "[bootstrap-hermes] Falta .venv/ — ejecutando ./scripts/init.sh..."
  ./scripts/init.sh
fi

# 1. Crear data/config.yaml desde plantilla vacía si aún no existe (nunca pisar)
TARGET_CONFIG="${JOBHUNTER_CONFIG_PATH:-$REPO_ROOT/data/config.yaml}"
if [[ -z "${JOBHUNTER_ENV_FILE:-}" && ! -f "$TARGET_CONFIG" && -f "$REPO_ROOT/app/examples/config.yaml.example" ]]; then
  mkdir -p "$(dirname "$TARGET_CONFIG")"
  cp "$REPO_ROOT/app/examples/config.yaml.example" "$TARGET_CONFIG"
  echo "[bootstrap-hermes] Creado $TARGET_CONFIG desde plantilla genérica."
fi

# 2. Sincronizar las 4 skills de producción hacia $HERMES_HOME/skills/
echo "[bootstrap-hermes] Sincronizando skills de producción en $HERMES_HOME_DIR/skills/ ($SKILL_MODE)..."
"$PYTHON_BIN" -m app.hermes.cli "${ENV_FILE_ARGS[@]}" sync-skills \
  --hermes-home "$HERMES_HOME_DIR" \
  --mode "$SKILL_MODE"

# 3. Compilar estáticos del Dashboard React si aún no existen
if [[ "$SKIP_FRONTEND_BUILD" -eq 0 && ! -f "$REPO_ROOT/app/frontend/dist/index.html" ]]; then
  echo "[bootstrap-hermes] Compilando Dashboard Web en app/frontend/dist/..."
  pnpm --dir app/frontend run build
fi

# 4. Generar manifiestos deterministas de cron y gateway Telegram en data/hermes/
echo "[bootstrap-hermes] Generando manifiestos de cron y gateway Telegram..."
"$PYTHON_BIN" -m app.hermes.cli "${ENV_FILE_ARGS[@]}" render-crons \
  --dashboard-url "$DASHBOARD_URL" \
  --write-to-data

# 5. Registro opcional de crons en Hermes CLI si se solicitó explícitamente
if [[ "$APPLY_CRONS" -eq 1 ]]; then
  if command -v "${HERMES_BIN:-hermes}" >/dev/null 2>&1; then
    echo "[bootstrap-hermes] Registrando crons en ${HERMES_BIN:-hermes}..."
    "$PYTHON_BIN" -m app.hermes.cli "${ENV_FILE_ARGS[@]}" render-crons --dashboard-url "$DASHBOARD_URL" \
      | "$PYTHON_BIN" -c '
import json, os, shlex, subprocess, sys
hermes_bin = os.environ.get("HERMES_BIN", "hermes")
manifest = json.load(sys.stdin)
for job in manifest["jobs"]:
    cmd = shlex.split(job["hermes_cli_command"])
    if cmd and cmd[0] == "hermes":
        cmd[0] = hermes_bin
    print("[bootstrap-hermes] ->", job["id"])
    subprocess.run(cmd, check=True)
'
  else
    echo "[bootstrap-hermes] Aviso: binario '${HERMES_BIN:-hermes}' no encontrado en PATH; comandos guardados en data/hermes/cron-manifest.json."
  fi
fi

# 6. Despliegue opcional con Docker Compose (Dashboard/API + Uptime Kuma v2)
if [[ "$USE_DOCKER" -eq 1 ]]; then
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    echo "[bootstrap-hermes] Validando docker-compose.yml y levantando stack Docker..."
    docker compose config -q
    docker compose up -d --build
  else
    echo "ERROR: --docker requiere Docker y el plugin 'docker compose' instalados." >&2
    exit 1
  fi
fi

# 7. Reporte final de diagnóstico (sin exponer secretos ni PII)
echo "[bootstrap-hermes] Diagnóstico de configuración:"
"$PYTHON_BIN" -m app.hermes.cli "${ENV_FILE_ARGS[@]}" check-setup \
  --hermes-home "$HERMES_HOME_DIR"

echo "[bootstrap-hermes] Listo."
exit 0
