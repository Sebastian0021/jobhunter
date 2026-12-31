#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# scripts/update.sh — Actualización segura con SemVer, backup WAL y rollback
# ==============================================================================

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [[ -z "${UV_CACHE_DIR:-}" && ! -w "${HOME:-/nonexistent}/.cache" ]]; then
  export UV_CACHE_DIR="/tmp/jobhunter-uv-cache"
fi

CHECK_ONLY="false"
AUTO_YES="false"
ALLOW_MAJOR="false"
SKIP_DEPS="false"
BRANCH="main"
REMOTE="origin"

usage() {
  cat <<'EOF'
Uso: ./scripts/update.sh [opciones]

Opciones:
  --check            Informa versión actual/remota, tipo (PATCH/MINOR/MAJOR) y notas sin mutar nada.
  --yes              Omite confirmación interactiva para PATCH/MINOR.
  --allow-major      Autoriza saltos MAJOR (por defecto se bloquean).
  --branch <ref>     Rama remota destino (default: main).
  --remote <name>    Nombre del remote Git (default: origin).
  --skip-deps        Omite sincronización uv/pnpm y build de Vite (útil en tests offline/CI).
  -h, --help         Muestra esta ayuda.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check)
      CHECK_ONLY="true"
      shift
      ;;
    --yes)
      AUTO_YES="true"
      shift
      ;;
    --allow-major)
      ALLOW_MAJOR="true"
      shift
      ;;
    --skip-deps)
      SKIP_DEPS="true"
      shift
      ;;
    --branch)
      [[ $# -ge 2 ]] || { echo "ERROR: --branch requiere un valor." >&2; exit 2; }
      BRANCH="$2"
      shift 2
      ;;
    --remote)
      [[ $# -ge 2 ]] || { echo "ERROR: --remote requiere un valor." >&2; exit 2; }
      REMOTE="$2"
      shift 2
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

export PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"

DATA_DIR="${JOBHUNTER_DATA_DIR:-$REPO_ROOT/data}"
DB_PATH="${JOBHUNTER_DB_PATH:-$DATA_DIR/jobs.sqlite}"
ENV_PATH="${JOBHUNTER_ENV_FILE:-$REPO_ROOT/.env}"
BACKUP_DIR="${JOBHUNTER_BACKUP_DIR:-$DATA_DIR/backups}"

TMP_DIR="$(mktemp -d)"
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

# 1. Verificar working tree limpio en archivos versionados (ignora harness/data excluidos)
if ! git diff --quiet || ! git diff --cached --quiet; then
  echo "ERROR: Hay cambios locales sin commitear en archivos versionados." >&2
  echo "Guardá o revertí tus cambios antes de ejecutar ./scripts/update.sh." >&2
  exit 1
fi

PREV_COMMIT="$(git rev-parse HEAD)"
PREV_SHORT="$(git rev-parse --short HEAD)"
PREV_VERSION="$("$PYTHON_BIN" -m app.shared.update_verify version --pyproject "$REPO_ROOT/pyproject.toml")"

# 2. Fetch del remote destino
echo "[update] Consultando $REMOTE/$BRANCH..."
git fetch "$REMOTE" "$BRANCH"

if ! git rev-parse --verify "$REMOTE/$BRANCH" >/dev/null 2>&1; then
  echo "ERROR: No existe la referencia remota $REMOTE/$BRANCH." >&2
  exit 1
fi

TARGET_COMMIT="$(git rev-parse "$REMOTE/$BRANCH")"
TARGET_SHORT="$(git rev-parse --short "$REMOTE/$BRANCH")"

TMP_PYPROJECT="$TMP_DIR/pyproject.toml"
if ! git show "$REMOTE/$BRANCH:pyproject.toml" >"$TMP_PYPROJECT" 2>/dev/null; then
  echo "ERROR: No se pudo leer pyproject.toml desde $REMOTE/$BRANCH." >&2
  exit 1
fi
TARGET_VERSION="$("$PYTHON_BIN" -m app.shared.update_verify version --pyproject "$TMP_PYPROJECT")"
UPDATE_KIND="$("$PYTHON_BIN" -m app.shared.update_verify classify "$PREV_VERSION" "$TARGET_VERSION")"
UPDATE_KIND_UPPER="$(printf '%s' "$UPDATE_KIND" | tr '[:lower:]' '[:upper:]')"

NOTES=""
TMP_CHANGELOG="$TMP_DIR/CHANGELOG.md"
if git show "$REMOTE/$BRANCH:CHANGELOG.md" >"$TMP_CHANGELOG" 2>/dev/null; then
  NOTES="$("$PYTHON_BIN" -m app.shared.update_verify notes "$TMP_CHANGELOG" "$TARGET_VERSION" || true)"
fi

echo "[update] Instalado : v$PREV_VERSION ($PREV_SHORT)"
echo "[update] Remoto    : v$TARGET_VERSION ($TARGET_SHORT) [$REMOTE/$BRANCH]"
echo "[update] Tipo      : $UPDATE_KIND_UPPER"

if [[ -n "$NOTES" ]]; then
  echo ""
  echo "--- Notas de versión ($TARGET_VERSION) ---"
  printf '%s\n' "$NOTES"
  echo "-----------------------------------------"
fi

# 3. Modo --check (simulación sin mutar nada)
if [[ "$CHECK_ONLY" == "true" ]]; then
  if [[ "$PREV_COMMIT" == "$TARGET_COMMIT" ]]; then
    echo "[update] Ya estás actualizado en $REMOTE/$BRANCH."
  elif [[ "$UPDATE_KIND" == "major" ]]; then
    echo "[update] ATENCIÓN: Salto MAJOR detectado. Para aplicarlo deberás ejecutar con --allow-major."
  fi
  exit 0
fi

if [[ "$PREV_COMMIT" == "$TARGET_COMMIT" ]]; then
  echo "[update] Ya estás en el último commit ($TARGET_SHORT). No hay cambios para aplicar."
  exit 0
fi

# 4. Bloqueo de saltos MAJOR sin --allow-major
if [[ "$UPDATE_KIND" == "major" && "$ALLOW_MAJOR" != "true" ]]; then
  echo "ERROR: Actualización MAJOR detectada ($PREV_VERSION -> $TARGET_VERSION)." >&2
  echo "Revisá las notas de migración y ejecutá nuevamente con --allow-major para confirmar." >&2
  exit 2
fi

# Confirmación interactiva solo si hay TTY y no se pasó --yes
if [[ "$AUTO_YES" != "true" && -t 0 ]]; then
  printf "¿Aplicar actualización %s (%s -> %s)? [y/N]: " "$UPDATE_KIND_UPPER" "$PREV_VERSION" "$TARGET_VERSION"
  read -r REPLY
  if [[ ! "$REPLY" =~ ^[YySs]$ ]]; then
    echo "[update] Actualización cancelada por el usuario."
    exit 0
  fi
fi

# 5. Backup online SQLite WAL + snapshot pre-update de datos privados
mkdir -p "$BACKUP_DIR"
BACKUP_SQLITE=""
if [[ -f "$DB_PATH" ]]; then
  echo "[update] Creando backup online WAL de SQLite..."
  BACKUP_JSON="$TMP_DIR/backup.json"
  if [[ -x "$REPO_ROOT/scripts/backup-db.sh" ]]; then
    JOBHUNTER_PYTHON_BIN="$PYTHON_BIN" JOBHUNTER_DB_PATH="$DB_PATH" JOBHUNTER_BACKUP_DIR="$BACKUP_DIR" \
      "$REPO_ROOT/scripts/backup-db.sh" >"$BACKUP_JSON"
  else
    "$PYTHON_BIN" -m app.shared.backup --db-path "$DB_PATH" --backup-dir "$BACKUP_DIR" >"$BACKUP_JSON"
  fi
  BACKUP_SQLITE="$("$PYTHON_BIN" -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["backup_path"])' "$BACKUP_JSON")"
  echo "[update] Backup SQLite guardado en: $BACKUP_SQLITE"
fi

SNAPSHOT_STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
SNAPSHOT_PATH="$BACKUP_DIR/update-snapshot-${SNAPSHOT_STAMP}.json"
SNAPSHOT_ARGS=(--data-dir "$DATA_DIR" --db-path "$DB_PATH" --output "$SNAPSHOT_PATH")
if [[ -f "$ENV_PATH" ]]; then
  SNAPSHOT_ARGS+=(--env-path "$ENV_PATH")
fi
"$PYTHON_BIN" -m app.shared.update_verify snapshot "${SNAPSHOT_ARGS[@]}" >/dev/null
echo "[update] Snapshot de datos privados guardado en: $SNAPSHOT_PATH"

PULLED="false"

rollback_update() {
  local reason="${1:-Error durante la actualización}"
  echo "" >&2
  echo "ERROR: $reason" >&2
  echo "[update] Ejecutando rollback automático a $PREV_COMMIT (v$PREV_VERSION)..." >&2
  git reset --hard "$PREV_COMMIT" >&2 || true

  if [[ "$PULLED" == "true" && -n "$BACKUP_SQLITE" && -f "$BACKUP_SQLITE" ]]; then
    echo "[update] Restaurando SQLite desde backup: $BACKUP_SQLITE" >&2
    rm -f "${DB_PATH}-wal" "${DB_PATH}-shm"
    cp -p "$BACKUP_SQLITE" "$DB_PATH"
  fi

  echo "[update] Rollback completado. Repositorio restaurado en $(git rev-parse --short HEAD)." >&2
  exit 1
}

# 6. Aplicar git pull --ff-only
echo "[update] Aplicando git pull --ff-only $REMOTE $BRANCH..."
if ! git pull --ff-only "$REMOTE" "$BRANCH"; then
  rollback_update "git pull --ff-only falló (revisá si tu rama divergió de $REMOTE/$BRANCH)."
fi
PULLED="true"

# 7. Sincronizar dependencias y compilar frontend (salvo --skip-deps)
if [[ "$SKIP_DEPS" != "true" ]]; then
  echo "[update] Sincronizando dependencias Python (uv sync --dev)..."
  if ! uv sync --dev; then
    rollback_update "uv sync --dev falló."
  fi

  echo "[update] Sincronizando dependencias Frontend (pnpm install --frozen-lockfile)..."
  if ! pnpm --dir app/frontend install --frozen-lockfile; then
    rollback_update "pnpm install falló."
  fi

  echo "[update] Compilando frontend (pnpm --dir app/frontend build)..."
  if ! pnpm --dir app/frontend build; then
    rollback_update "vite build falló."
  fi
fi

# 8. Verificar migraciones SQLite y datos privados contra el snapshot
echo "[update] Verificando integridad post-update de datos privados y SQLite..."
VERIFY_ARGS=(--data-dir "$DATA_DIR" --db-path "$DB_PATH" --snapshot "$SNAPSHOT_PATH")
if [[ -f "$ENV_PATH" ]]; then
  VERIFY_ARGS+=(--env-path "$ENV_PATH")
fi
if ! "$PYTHON_BIN" -m app.shared.update_verify verify "${VERIFY_ARGS[@]}"; then
  rollback_update "La verificación post-update de datos privados/SQLite detectó errores."
fi

# 9. Smoke tests post-update
if [[ -n "${JOBHUNTER_UPDATE_SMOKE_CMD:-}" ]]; then
  echo "[update] Ejecutando smoke test post-update personalizado..."
  if ! bash -c "$JOBHUNTER_UPDATE_SMOKE_CMD"; then
    rollback_update "El smoke test post-update falló."
  fi
elif [[ "$SKIP_DEPS" != "true" ]]; then
  echo "[update] Ejecutando suite de verificación (pytest)..."
  if ! "$PYTHON_BIN" -m pytest -q; then
    rollback_update "pytest post-update falló."
  fi
else
  echo "[update] Ejecutando smoke test mínimo de importación (--skip-deps)..."
  if ! "$PYTHON_BIN" -c "import app.shared.update_verify"; then
    rollback_update "El smoke test de importación falló."
  fi
fi

NEW_SHORT="$(git rev-parse --short HEAD)"
echo "[update] OK: Actualización $UPDATE_KIND_UPPER completada (v$PREV_VERSION -> v$TARGET_VERSION, commit $NEW_SHORT)."
exit 0
