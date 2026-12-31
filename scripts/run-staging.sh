#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# scripts/run-staging.sh — Entorno de staging aislado en :8001 (nunca toca data/)
# ==============================================================================

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

PORT="8001"
HOST="127.0.0.1"
COPY_DATA="false"
DRY_RUN="false"
STAGING_DATA_DIR="$REPO_ROOT/.staging-data"
SOURCE_DATA_DIR="${JOBHUNTER_SOURCE_DATA_DIR:-$REPO_ROOT/data}"

usage() {
  cat <<'EOF'
Uso: ./scripts/run-staging.sh [opciones]

Levanta la app en un entorno de staging aislado (default: http://127.0.0.1:8001)
usando .staging-data/ en lugar del directorio real data/.

Opciones:
  --port <N>         Puerto HTTP (default: 8001).
  --host <addr>      Dirección bind (default: 127.0.0.1).
  --copy-data        Copia config.yaml, users/ (preservando 0600 en contact.yaml)
                     y respaldo online WAL de jobs.sqlite hacia staging.
  --data-dir <path>  Directorio aislado de staging (default: ./.staging-data;
                     prohibido apuntar al directorio real ./data).
  --dry-run          Prepara staging (y --copy-data si se pidió), muestra la
                     configuración resuelta y sale sin levantar uvicorn.
  -h, --help         Muestra esta ayuda.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --port)
      [[ $# -ge 2 ]] || { echo "ERROR: --port requiere un número." >&2; exit 2; }
      PORT="$2"
      shift 2
      ;;
    --host)
      [[ $# -ge 2 ]] || { echo "ERROR: --host requiere un valor." >&2; exit 2; }
      HOST="$2"
      shift 2
      ;;
    --copy-data)
      COPY_DATA="true"
      shift
      ;;
    --data-dir)
      [[ $# -ge 2 ]] || { echo "ERROR: --data-dir requiere una ruta." >&2; exit 2; }
      STAGING_DATA_DIR="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN="true"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Opción desconocida: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ ! "$PORT" =~ ^[0-9]+$ ]] || (( PORT < 1 || PORT > 65535 )); then
  echo "ERROR: Puerto inválido: $PORT" >&2
  exit 2
fi

if [[ -n "${JOBHUNTER_PYTHON_BIN:-}" && -x "${JOBHUNTER_PYTHON_BIN}" ]]; then
  PYTHON_BIN="$JOBHUNTER_PYTHON_BIN"
elif [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
  PYTHON_BIN="$REPO_ROOT/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3)"
else
  echo "ERROR: No se encontró intérprete Python (.venv/bin/python ni python3)." >&2
  exit 1
fi

# Guardia de aislamiento: jamás apuntar al data/ real de producción
RESOLVED_STAGING="$("$PYTHON_BIN" -c 'import pathlib, sys; print(pathlib.Path(sys.argv[1]).resolve())' "$STAGING_DATA_DIR")"
RESOLVED_PROD_DATA="$("$PYTHON_BIN" -c 'import pathlib, sys; print(pathlib.Path(sys.argv[1]).resolve())' "$REPO_ROOT/data")"
RESOLVED_SOURCE_DATA="$("$PYTHON_BIN" -c 'import pathlib, sys; print(pathlib.Path(sys.argv[1]).resolve())' "$SOURCE_DATA_DIR")"

if [[ "$RESOLVED_STAGING" == "$RESOLVED_PROD_DATA" || "$RESOLVED_STAGING" == "$RESOLVED_SOURCE_DATA" ]]; then
  echo "ERROR: Staging no puede apuntar al directorio real de datos ($RESOLVED_STAGING)." >&2
  exit 1
fi

mkdir -p "$RESOLVED_STAGING"

if [[ "$COPY_DATA" == "true" ]]; then
  echo "[staging] Copiando snapshot limpio desde $RESOLVED_SOURCE_DATA hacia $RESOLVED_STAGING..."
  if [[ -f "$RESOLVED_SOURCE_DATA/config.yaml" ]]; then
    cp -p "$RESOLVED_SOURCE_DATA/config.yaml" "$RESOLVED_STAGING/config.yaml"
  fi

  if [[ -d "$RESOLVED_SOURCE_DATA/users" ]]; then
    rm -rf "$RESOLVED_STAGING/users"
    cp -a "$RESOLVED_SOURCE_DATA/users" "$RESOLVED_STAGING/users"
    while IFS= read -r -d '' contact_file; do
      chmod 600 "$contact_file"
    done < <(find "$RESOLVED_STAGING/users" -type f -name 'contact.yaml' -print0)
  fi

  if [[ -f "$RESOLVED_SOURCE_DATA/jobs.sqlite" ]]; then
    rm -f "$RESOLVED_STAGING/jobs.sqlite" "$RESOLVED_STAGING/jobs.sqlite-wal" "$RESOLVED_STAGING/jobs.sqlite-shm"
    "$PYTHON_BIN" - "$RESOLVED_SOURCE_DATA/jobs.sqlite" "$RESOLVED_STAGING/jobs.sqlite" <<'PY'
import os
import sqlite3
import sys
from pathlib import Path

src_path = Path(sys.argv[1])
dst_path = Path(sys.argv[2])
src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True, timeout=30.0)
dst = sqlite3.connect(str(dst_path), timeout=30.0)
try:
    src.backup(dst, pages=256)
    rows = dst.execute("PRAGMA integrity_check;").fetchall()
    if len(rows) != 1 or str(rows[0][0]).lower() != "ok":
        raise SystemExit(f"ERROR: Backup SQLite para staging falló integrity_check: {rows!r}")
finally:
    src.close()
    dst.close()
os.chmod(dst_path, 0o600)
PY
  fi
fi

export JOBHUNTER_DATA_DIR="$RESOLVED_STAGING"
export JOBHUNTER_CONFIG_PATH="$RESOLVED_STAGING/config.yaml"
export JOBHUNTER_DB_PATH="$RESOLVED_STAGING/jobs.sqlite"

echo "[staging] URL               : http://${HOST}:${PORT}"
echo "[staging] JOBHUNTER_DATA_DIR: $JOBHUNTER_DATA_DIR"
echo "[staging] JOBHUNTER_DB_PATH : $JOBHUNTER_DB_PATH"

if [[ "$DRY_RUN" == "true" ]]; then
  echo "[staging] Dry-run completado sin iniciar uvicorn."
  exit 0
fi

if [[ ! -f "$REPO_ROOT/app/frontend/dist/index.html" ]]; then
  echo "[staging] AVISO: app/frontend/dist/index.html no existe aún. Ejecutá 'pnpm --dir app/frontend build' para ver el Dashboard." >&2
fi

exec "$PYTHON_BIN" -m uvicorn app.backend.api.main:create_app --factory --host "$HOST" --port "$PORT"
