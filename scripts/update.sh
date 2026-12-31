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
RESTART_MODE="auto"
RESTART_MODE_EXPLICIT="false"
HEALTH_URL="${JOBHUNTER_HEALTH_URL:-}"
HEALTH_TIMEOUT="${JOBHUNTER_HEALTH_TIMEOUT:-30}"
HEALTH_INTERVAL="${JOBHUNTER_HEALTH_INTERVAL:-1}"

usage() {
  cat <<'EOF'
Uso: ./scripts/update.sh [opciones]

Opciones:
  --check                 Informa versión actual/remota, tipo (PATCH/MINOR/MAJOR) y notas sin mutar nada.
  --yes                   Omite confirmación interactiva para PATCH/MINOR.
  --allow-major           Autoriza saltos MAJOR (por defecto se bloquean).
  --branch <ref>          Rama remota destino (default: main).
  --remote <name>         Nombre del remote Git (default: origin).
  --skip-deps             Omite sincronización uv/pnpm y build de Vite (útil en tests offline/CI).
  --restart-mode <modo>   Reinicio post-update: auto|systemd|docker|uvicorn|none (default: auto).
  --health-url <url>      URL /health a verificar tras el reinicio (default: autodetectada o http://127.0.0.1:8000/health).
  -h, --help              Muestra esta ayuda.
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
    --restart-mode)
      [[ $# -ge 2 ]] || { echo "ERROR: --restart-mode requiere un valor (auto|systemd|docker|uvicorn|none)." >&2; exit 2; }
      case "$2" in
        auto|systemd|docker|uvicorn|none)
          RESTART_MODE="$2"
          RESTART_MODE_EXPLICIT="true"
          ;;
        *)
          echo "ERROR: Valor inválido para --restart-mode: '$2'. Valores permitidos: auto, systemd, docker, uvicorn, none." >&2
          exit 2
          ;;
      esac
      shift 2
      ;;
    --health-url)
      [[ $# -ge 2 ]] || { echo "ERROR: --health-url requiere una URL." >&2; exit 2; }
      HEALTH_URL="$2"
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
RESTART_PERFORMED="false"
DETECTED_HEALTH_URL=""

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

  if [[ "$RESTART_PERFORMED" == "true" ]]; then
    echo "[update] AVISO: El servicio se reinició antes del rollback; verificá o reiniciá el proceso manualmente si sigue activo." >&2
  fi

  echo "[update] Rollback completado. Repositorio restaurado en $(git rev-parse --short HEAD)." >&2
  exit 1
}

run_custom_restart_cmd() {
  echo "[update] Ejecutando comando de reinicio personalizado (JOBHUNTER_RESTART_CMD)..."
  if ! bash -c "$JOBHUNTER_RESTART_CMD"; then
    rollback_update "El comando de reinicio personalizado (JOBHUNTER_RESTART_CMD) falló."
  fi
  RESTART_PERFORMED="true"
}

restart_systemd() {
  local explicit="${1:-false}"
  if ! command -v systemctl >/dev/null 2>&1; then
    if [[ "$explicit" == "true" ]]; then
      rollback_update "No se encontró systemctl para reiniciar el servicio systemd."
    fi
    return 1
  fi

  local -a candidates=()
  if [[ -n "${JOBHUNTER_SYSTEMD_SERVICE:-}" ]]; then
    candidates=("$JOBHUNTER_SYSTEMD_SERVICE")
  else
    candidates=("job-hunter.service" "jobhunter.service")
  fi

  local unit
  for unit in "${candidates[@]}"; do
    if systemctl is-active --quiet "$unit" 2>/dev/null; then
      echo "[update] Reiniciando servicio systemd (system): $unit..."
      if ! systemctl restart "$unit"; then
        rollback_update "Falló el reinicio del servicio systemd '$unit'."
      fi
      RESTART_PERFORMED="true"
      return 0
    fi
    if systemctl --user is-active --quiet "$unit" 2>/dev/null; then
      echo "[update] Reiniciando servicio systemd (user): $unit..."
      if ! systemctl --user restart "$unit"; then
        rollback_update "Falló el reinicio del servicio systemd de usuario '$unit'."
      fi
      RESTART_PERFORMED="true"
      return 0
    fi
  done

  if [[ "$explicit" == "true" ]]; then
    if [[ -n "${JOBHUNTER_SYSTEMD_SERVICE:-}" ]]; then
      if systemctl cat "$JOBHUNTER_SYSTEMD_SERVICE" >/dev/null 2>&1; then
        echo "[update] Reiniciando servicio systemd (system): $JOBHUNTER_SYSTEMD_SERVICE..."
        if ! systemctl restart "$JOBHUNTER_SYSTEMD_SERVICE"; then
          rollback_update "Falló el reinicio del servicio systemd '$JOBHUNTER_SYSTEMD_SERVICE'."
        fi
        RESTART_PERFORMED="true"
        return 0
      fi
      if systemctl --user cat "$JOBHUNTER_SYSTEMD_SERVICE" >/dev/null 2>&1; then
        echo "[update] Reiniciando servicio systemd (user): $JOBHUNTER_SYSTEMD_SERVICE..."
        if ! systemctl --user restart "$JOBHUNTER_SYSTEMD_SERVICE"; then
          rollback_update "Falló el reinicio del servicio systemd de usuario '$JOBHUNTER_SYSTEMD_SERVICE'."
        fi
        RESTART_PERFORMED="true"
        return 0
      fi
      rollback_update "No se encontró el servicio systemd '$JOBHUNTER_SYSTEMD_SERVICE'."
    fi
    rollback_update "No se encontró ningún servicio systemd activo (definí JOBHUNTER_SYSTEMD_SERVICE si usa otro nombre)."
  fi

  return 1
}

restart_docker() {
  local explicit="${1:-false}"
  local has_compose="false"
  if [[ -f "$REPO_ROOT/docker-compose.yml" || -f "$REPO_ROOT/compose.yml" ]]; then
    has_compose="true"
  fi

  if [[ "$has_compose" != "true" ]] || ! command -v docker >/dev/null 2>&1; then
    if [[ "$explicit" == "true" ]]; then
      rollback_update "No se encontró docker o docker-compose.yml en el repositorio."
    fi
    return 1
  fi

  if [[ "$explicit" != "true" ]]; then
    local running_services=""
    running_services="$(docker compose ps --status running --services 2>/dev/null || true)"
    if [[ -z "$running_services" ]]; then
      return 1
    fi
  fi

  echo "[update] Reiniciando servicios Docker (docker compose up -d --build)..."
  if ! docker compose up -d --build; then
    rollback_update "Falló el reinicio con 'docker compose up -d --build'."
  fi
  RESTART_PERFORMED="true"
  return 0
}

detect_uvicorn_process() {
  "$PYTHON_BIN" - "$REPO_ROOT" "${JOBHUNTER_PID_FILE:-}" <<'PY'
import os
import shlex
import subprocess
import sys
from pathlib import Path

repo_root = os.path.realpath(sys.argv[1])
pid_file = sys.argv[2]


def parse_host_port(args: list[str]) -> tuple[str, str]:
    host, port = "127.0.0.1", "8000"
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--host" and idx + 1 < len(args):
            host = args[idx + 1]
            idx += 2
            continue
        if tok.startswith("--host="):
            host = tok.split("=", 1)[1]
        elif tok == "--port" and idx + 1 < len(args):
            port = args[idx + 1]
            idx += 2
            continue
        elif tok.startswith("--port="):
            port = tok.split("=", 1)[1]
        idx += 1
    return host, port


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def read_cmdline(pid: int) -> list[str]:
    proc_cmd = Path(f"/proc/{pid}/cmdline")
    if proc_cmd.is_file():
        raw = proc_cmd.read_bytes().split(b"\x00")
        return [part.decode("utf-8", errors="ignore") for part in raw if part]
    out = subprocess.run(
        ["ps", "-p", str(pid), "-o", "args="],
        capture_output=True,
        text=True,
        check=False,
    )
    return shlex.split(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else []


if pid_file and Path(pid_file).is_file():
    raw_pid = Path(pid_file).read_text(encoding="utf-8").strip()
    if raw_pid.isdigit() and pid_alive(int(raw_pid)):
        pid = int(raw_pid)
        host, port = parse_host_port(read_cmdline(pid))
        print(f"{pid}\t{host}\t{port}")
        sys.exit(0)

my_pid = os.getpid()
proc_root = Path("/proc")
if proc_root.is_dir():
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == my_pid:
            continue
        try:
            args = read_cmdline(pid)
        except OSError:
            continue
        joined = " ".join(args)
        if "uvicorn" not in joined or "app.backend.api.main:app" not in joined:
            continue
        try:
            cwd = os.path.realpath(str(entry / "cwd"))
        except OSError:
            cwd = ""
        if cwd == repo_root or repo_root in joined:
            host, port = parse_host_port(args)
            print(f"{pid}\t{host}\t{port}")
            sys.exit(0)

sys.exit(1)
PY
}

restart_uvicorn() {
  local explicit="${1:-false}"
  local detected=""
  local uvicorn_pid=""
  local uvicorn_host="127.0.0.1"
  local uvicorn_port="8000"

  if detected="$(detect_uvicorn_process 2>/dev/null)"; then
    IFS=$'\t' read -r uvicorn_pid uvicorn_host uvicorn_port <<<"$detected"
  elif [[ "$explicit" != "true" ]]; then
    return 1
  fi

  if [[ -n "$uvicorn_pid" ]]; then
    echo "[update] Deteniendo proceso uvicorn existente (PID $uvicorn_pid)..."
    kill -TERM "$uvicorn_pid" 2>/dev/null || true
    local waited=0
    while kill -0 "$uvicorn_pid" 2>/dev/null && [[ "$waited" -lt 50 ]]; do
      sleep 0.2
      waited=$((waited + 1))
    done
    if kill -0 "$uvicorn_pid" 2>/dev/null; then
      echo "[update] El proceso uvicorn (PID $uvicorn_pid) no respondió a SIGTERM; enviando SIGKILL..."
      kill -KILL "$uvicorn_pid" 2>/dev/null || true
      sleep 0.5
    fi
  fi

  mkdir -p "$BACKUP_DIR"
  local uvicorn_log="$BACKUP_DIR/uvicorn.log"
  echo "[update] Iniciando uvicorn desacoplado en ${uvicorn_host}:${uvicorn_port} (log: $uvicorn_log)..."

  local new_pid=""
  if command -v setsid >/dev/null 2>&1; then
    setsid "$PYTHON_BIN" -m uvicorn app.backend.api.main:app --host "$uvicorn_host" --port "$uvicorn_port" </dev/null >>"$uvicorn_log" 2>&1 &
    new_pid=$!
  else
    nohup "$PYTHON_BIN" -m uvicorn app.backend.api.main:app --host "$uvicorn_host" --port "$uvicorn_port" </dev/null >>"$uvicorn_log" 2>&1 &
    new_pid=$!
  fi

  if [[ -n "${JOBHUNTER_PID_FILE:-}" ]]; then
    mkdir -p "$(dirname "$JOBHUNTER_PID_FILE")"
    printf '%s\n' "$new_pid" >"$JOBHUNTER_PID_FILE"
  fi

  local health_host="$uvicorn_host"
  if [[ "$health_host" == "0.0.0.0" || "$health_host" == "::" ]]; then
    health_host="127.0.0.1"
  fi
  DETECTED_HEALTH_URL="http://${health_host}:${uvicorn_port}/health"
  RESTART_PERFORMED="true"
  return 0
}

verify_health_version() {
  local raw_url="$1"
  local expected_version="$2"
  local timeout_sec="$3"
  local interval_sec="$4"

  echo "[update] Verificando salud post-reinicio en $raw_url (esperando version=$expected_version, timeout=${timeout_sec}s)..."
  if ! "$PYTHON_BIN" - "$raw_url" "$expected_version" "$timeout_sec" "$interval_sec" <<'PY'
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

raw_url, expected_version, raw_timeout, raw_interval = sys.argv[1:5]
try:
    timeout_sec = float(raw_timeout)
    interval_sec = float(raw_interval)
except ValueError:
    print(
        f"ERROR: JOBHUNTER_HEALTH_TIMEOUT ({raw_timeout}) o JOBHUNTER_HEALTH_INTERVAL ({raw_interval}) no son numéricos.",
        file=sys.stderr,
    )
    sys.exit(2)

parsed = urllib.parse.urlsplit(raw_url)
hostname = parsed.hostname or "127.0.0.1"
if hostname in {"0.0.0.0", "::"}:
    netloc = "127.0.0.1"
    if parsed.port is not None:
        netloc = f"{netloc}:{parsed.port}"
    url = urllib.parse.urlunsplit(
        (parsed.scheme or "http", netloc, parsed.path, parsed.query, parsed.fragment)
    )
else:
    url = raw_url

deadline = time.monotonic() + max(0.0, timeout_sec)
last_detail = "sin respuesta"

while True:
    remaining = deadline - time.monotonic()
    req_timeout = max(0.5, min(3.0, remaining if remaining > 0 else 0.5))
    try:
        with urllib.request.urlopen(url, timeout=req_timeout) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read().decode("utf-8", errors="replace")
            if status == 200:
                try:
                    payload = json.loads(body)
                except json.JSONDecodeError as exc:
                    last_detail = f"HTTP 200 con JSON inválido ({exc})"
                else:
                    observed = payload.get("version") if isinstance(payload, dict) else None
                    if str(observed) == expected_version:
                        print(f"[update] Health-check OK en {url} (HTTP 200, version={observed}).")
                        sys.exit(0)
                    last_detail = f"HTTP 200 con version={observed!r} (se esperaba {expected_version!r})"
            else:
                last_detail = f"HTTP {status}"
    except urllib.error.HTTPError as exc:
        last_detail = f"HTTP {exc.code}"
    except Exception as exc:
        last_detail = f"error de conexión ({exc})"

    if time.monotonic() >= deadline:
        print(
            f"ERROR: Falló la verificación de salud en {url} tras {timeout_sec:g}s: {last_detail}.",
            file=sys.stderr,
        )
        sys.exit(1)
    time.sleep(max(0.05, min(interval_sec, max(0.05, deadline - time.monotonic()))))
PY
  then
    rollback_update "La verificación post-reinicio en $raw_url no confirmó la versión $expected_version."
  fi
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

# 10. Reinicio automático de procesos y verificación /health.version
if [[ "$RESTART_MODE" == "none" ]]; then
  echo "[update] Reinicio automático omitido (--restart-mode none)."
elif [[ "$RESTART_MODE" == "auto" ]]; then
  if [[ -n "${JOBHUNTER_RESTART_CMD:-}" ]]; then
    run_custom_restart_cmd
  elif [[ "$SKIP_DEPS" == "true" && "$RESTART_MODE_EXPLICIT" != "true" ]]; then
    echo "[update] Reinicio automático omitido bajo --skip-deps (usá --restart-mode <modo> o JOBHUNTER_RESTART_CMD para activarlo)."
  else
    if restart_systemd "false"; then
      :
    elif restart_docker "false"; then
      :
    elif restart_uvicorn "false"; then
      :
    else
      echo "[update] No se detectó ningún servicio en ejecución (systemd, Docker ni uvicorn); no se requiere reinicio."
    fi
  fi
elif [[ "$RESTART_MODE" == "systemd" ]]; then
  restart_systemd "true"
elif [[ "$RESTART_MODE" == "docker" ]]; then
  restart_docker "true"
elif [[ "$RESTART_MODE" == "uvicorn" ]]; then
  restart_uvicorn "true"
fi

if [[ "$RESTART_PERFORMED" == "true" ]]; then
  EFFECTIVE_HEALTH_URL="${HEALTH_URL:-${DETECTED_HEALTH_URL:-http://127.0.0.1:8000/health}}"
  verify_health_version "$EFFECTIVE_HEALTH_URL" "$TARGET_VERSION" "$HEALTH_TIMEOUT" "$HEALTH_INTERVAL"
fi

NEW_SHORT="$(git rev-parse --short HEAD)"
echo "[update] OK: Actualización $UPDATE_KIND_UPPER completada (v$PREV_VERSION -> v$TARGET_VERSION, commit $NEW_SHORT)."
exit 0
