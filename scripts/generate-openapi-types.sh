#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# scripts/generate-openapi-types.sh — FastAPI OpenAPI → TypeScript (openapi-typescript)
# Offline: exporta el esquema desde create_app() sin levantar servidor.
# Uso: ./scripts/generate-openapi-types.sh [--check]
# ==============================================================================

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

OUTPUT="app/frontend/src/lib/api-schema.d.ts"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

.venv/bin/python -m app.backend.api.export_openapi > "$TMP_DIR/openapi.json"
pnpm --dir app/frontend exec openapi-typescript "$TMP_DIR/openapi.json" \
  --output "$TMP_DIR/api-schema.d.ts" --alphabetize >/dev/null

if [[ "${1:-}" == "--check" ]]; then
  if ! diff -q "$TMP_DIR/api-schema.d.ts" "$OUTPUT" >/dev/null 2>&1; then
    echo "ERROR: $OUTPUT desactualizado. Ejecutá ./scripts/generate-openapi-types.sh" >&2
    exit 1
  fi
  echo "OK: contratos TypeScript sincronizados con OpenAPI."
  exit 0
fi

cp "$TMP_DIR/api-schema.d.ts" "$OUTPUT"
echo "Generado $OUTPUT"
