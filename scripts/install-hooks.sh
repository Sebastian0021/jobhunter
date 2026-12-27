#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# scripts/install-hooks.sh — Instala un Git pre-commit hook portable
# Bloquea .env (salvo .env.example), toda la carpeta data/ y ejecuta check.sh.
# ==============================================================================

REPO_ROOT="$(git rev-parse --show-toplevel)"
HOOKS_DIR="$(git rev-parse --git-path hooks)"
HOOK_PATH="${HOOKS_DIR}/pre-commit"

mkdir -p "$HOOKS_DIR"

cat > "$HOOK_PATH" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

# 1. Bloquear archivos .env (excepto .env.example) y USER_PATHS (data/, secrets/, private/)
STAGED_FILES="$(git diff --cached --name-only --diff-filter=ACMR)"

if [[ -n "$STAGED_FILES" ]]; then
  BLOCKED_ENV="$(
    printf '%s\n' "$STAGED_FILES" \
      | grep -E '(^|/)\.env(\..+)?$' \
      | grep -vE '(^|/)\.env\.example$' || true
  )"
  if [[ -n "$BLOCKED_ENV" ]]; then
    echo "ERROR [pre-commit]: No se permite commitear archivos .env:" >&2
    echo "$BLOCKED_ENV" >&2
    exit 1
  fi

  BLOCKED_USER_PATHS="$(
    printf '%s\n' "$STAGED_FILES" \
      | grep -E '(^|/)(data|private|secrets|\.worktrees)/' || true
  )"
  if [[ -n "$BLOCKED_USER_PATHS" ]]; then
    echo "ERROR [pre-commit]: No se permite commitear data/, datos privados ni worktrees:" >&2
    echo "$BLOCKED_USER_PATHS" >&2
    exit 1
  fi
fi

# 2. Ejecutar el gate determinista del repositorio
if [[ ! -x "$REPO_ROOT/scripts/check.sh" ]]; then
  echo "ERROR [pre-commit]: No se encontró $REPO_ROOT/scripts/check.sh ejecutable." >&2
  exit 1
fi

"$REPO_ROOT/scripts/check.sh"
EOF

chmod +x "$HOOK_PATH"
echo "OK: pre-commit hook instalado en $HOOK_PATH"
