#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# scripts/backup-db.sh — Respaldo online seguro de SQLite WAL (con rotación)
# Usa sqlite3.Connection.backup() + PRAGMA integrity_check (nunca copia cruda).
# ==============================================================================

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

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

ARGS=()
if [[ -n "${JOBHUNTER_DB_PATH:-}" ]]; then
  ARGS+=(--db-path "$JOBHUNTER_DB_PATH")
fi
if [[ -n "${JOBHUNTER_BACKUP_DIR:-}" ]]; then
  ARGS+=(--backup-dir "$JOBHUNTER_BACKUP_DIR")
fi
if [[ -n "${JOBHUNTER_BACKUP_KEEP_LAST:-}" ]]; then
  ARGS+=(--keep-last "$JOBHUNTER_BACKUP_KEEP_LAST")
fi

exec "$PYTHON_BIN" -m app.shared.backup "${ARGS[@]}" "$@"
