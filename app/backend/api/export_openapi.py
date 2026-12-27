"""Print the FastAPI OpenAPI schema as deterministic JSON (no running server needed)."""

from __future__ import annotations

import json
import sys

from app.backend.api.main import create_app


def build_openapi_json() -> str:
    return json.dumps(create_app().openapi(), indent=2, sort_keys=True, ensure_ascii=False)


def main() -> int:
    sys.stdout.write(build_openapi_json() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
