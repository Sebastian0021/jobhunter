"""Anti-drift gate: generated TypeScript contracts must mirror the live FastAPI OpenAPI schema."""

from __future__ import annotations

import re
from pathlib import Path

from app.backend.api.main import create_app

SCHEMA_TS = Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "api-schema.d.ts"


def test_generated_ts_contracts_cover_every_openapi_path_and_schema() -> None:
    assert SCHEMA_TS.is_file(), "Run ./scripts/generate-openapi-types.sh"
    ts_source = SCHEMA_TS.read_text(encoding="utf-8")
    spec = create_app().openapi()

    ts_paths = set(re.findall(r'^    "(/[^"]*)": \{$', ts_source, flags=re.M))
    assert ts_paths == set(spec["paths"]), "api-schema.d.ts paths drifted from OpenAPI"

    ts_schemas = set(re.findall(r"^        ([A-Za-z0-9_]+): ", ts_source, flags=re.M))
    missing = set(spec["components"]["schemas"]) - ts_schemas
    assert not missing, f"api-schema.d.ts missing schemas: {sorted(missing)}"


def test_openapi_never_exposes_pii_or_host_paths() -> None:
    serialized = str(create_app().openapi()).lower()
    for forbidden in ("candidate_", "cv_pdf_path", "description_raw_path"):
        assert forbidden not in serialized
