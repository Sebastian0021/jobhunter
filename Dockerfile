# syntax=docker/dockerfile:1

# ==============================================================================
# Stage 1: Frontend static bundle builder (Vite + React + Tailwind + shadcn/ui)
# ==============================================================================
FROM node:22-slim AS frontend-builder

WORKDIR /src/app/frontend

RUN corepack enable && corepack prepare pnpm@10 --activate

COPY app/frontend/package.json app/frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

COPY app/frontend/ ./
RUN pnpm run build

# ==============================================================================
# Stage 2: Isolated Python runtime (.venv via uv) + offline Typst cache warmup
# ==============================================================================
FROM python:3.12-slim AS python-builder

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /uvx /usr/local/bin/

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Pre-warm RenderCV v2 Typst packages inside /app/.venv/share/typst-cache
# (consumed automatically by app/backend/cv_engine/rendercv_runner.py offline).
RUN mkdir -p /app/.venv/share/typst-cache \
    && XDG_CACHE_HOME=/app/.venv/share/typst-cache /app/.venv/bin/python -c "\
import subprocess, tempfile; \
from pathlib import Path; \
td = tempfile.TemporaryDirectory(); \
p = Path(td.name) / 'warmup.yaml'; \
p.write_text('cv:\n  name: Warmup\n  sections:\n    summary:\n      - Warmup.\n', encoding='utf-8'); \
subprocess.run(['/app/.venv/bin/rendercv', 'render', str(p), '-nomd', '-nohtml', '-nopng', '-q'], check=True, cwd=td.name); \
td.cleanup()"

# ==============================================================================
# Stage 3: Minimal non-root runtime (FastAPI + React SPA + offline RenderCV)
# ==============================================================================
FROM python:3.12-slim AS runtime

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 10001 jobhunter \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin jobhunter

WORKDIR /app

COPY --from=python-builder --chown=jobhunter:jobhunter /app/.venv /app/.venv
COPY --chown=jobhunter:jobhunter pyproject.toml .env.example ./
COPY --chown=jobhunter:jobhunter app/__init__.py /app/app/__init__.py
COPY --chown=jobhunter:jobhunter app/shared /app/app/shared
COPY --chown=jobhunter:jobhunter app/backend /app/app/backend
COPY --chown=jobhunter:jobhunter app/hermes /app/app/hermes
COPY --chown=jobhunter:jobhunter app/skills /app/app/skills
COPY --chown=jobhunter:jobhunter app/examples /app/app/examples
COPY --from=frontend-builder --chown=jobhunter:jobhunter /src/app/frontend/dist /app/app/frontend/dist
COPY --chown=jobhunter:jobhunter scripts/backup-db.sh /app/scripts/backup-db.sh

RUN mkdir -p /app/data/profiles/tracks /app/data/backups \
    && chown -R jobhunter:jobhunter /app/data \
    && chmod +x /app/scripts/backup-db.sh

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    JOBHUNTER_DATA_DIR=/app/data \
    JOBHUNTER_CONFIG_PATH=/app/data/config.yaml \
    JOBHUNTER_DB_PATH=/app/data/jobs.sqlite

USER jobhunter

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

CMD ["uvicorn", "app.backend.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
