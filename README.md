# job-hunter

Plataforma personal *self-hosted* y *human-in-the-loop* para búsqueda de empleo multi-portal con **motor híbrido en 2 etapas** (ingesta + ranking léxico ponderado \$0 con desglose transparente + enriquecimiento lazy de descripciones + evaluación IA prioritaria), tailoring de CVs anti-alucinación con RenderCV v2 y seguimiento de postulaciones para **1 a N perfiles profesionales dinámicos**.

> **Cero hardcoding:** el sistema arranca completamente en blanco (`0` perfiles). Toda configuración de país, idioma, moneda, portales y perfiles vive en `data/` y `.env` (excluidos de Git), creada dinámicamente por el usuario (vía Telegram con Hermes o editando YAML desde `app/examples/`).

## Motor de búsqueda híbrido y editor de Palabras y Pesos

- **Conectores configurables:** `computrabajo` (`httpx` + `BeautifulSoup`), `indeed_cffi` (`curl_cffi` con suplantación TLS real), `linkedin_guest` (endpoint guest público de solo lectura, sin login, cookies ni *auto-apply*), `aeok` (bolsas HTML tabulares), además de `json_api`, `jobspy`, `apify` e `imap_eml`.
- **Sistema unificado de pesos (`keyword_weights`):** un único mapa de pesos (`-20..+20`) compartido entre el motor léxico (\$0), el evaluador IA (`ats-scorer`) y el Dashboard Web, sin pisar jamás las evaluaciones IA ya calculadas.
- **Dashboard Web con transparencia total:** muestra por cada oferta el desglose exacto de términos que sumaron o restaron puntaje e incluye la pestaña **Palabras y Pesos** (`GET/PUT /api/tracks/{track_id}/scoring`) para editar prioridades, penalizaciones, `dealbreakers` y `search_queries` y recalcular ofertas al instante.

## Instalación autónoma en 1 prompt (Hermes Agent)

Si usás **Hermes Agent** con suscripción **OpenCode Go (`opencode-go`)**, solo tenés que pasarle el link del repositorio y pedirle que siga [`INSTALL_AGENT.md`](INSTALL_AGENT.md):

> *"Hermes, instalá `<URL-de-este-repo>` siguiendo `INSTALL_AGENT.md`."*

Hermes clonará el proyecto, inicializará los entornos aislados, registrará las 4 skills en `~/.hermes/skills/`, configurará los crons y te pedirá únicamente las claves faltantes antes de iniciar el onboarding de tus perfiles por Telegram.

## Estructura del producto

```text
.
├── INSTALL_AGENT.md     # Guía de instalación autónoma 1-prompt para Hermes Agent
├── Dockerfile           # Imagen multi-stage (React SPA + FastAPI + Typst offline no-root)
├── docker-compose.yml   # Stack self-hosted: job-hunter + Uptime Kuma v2
├── .dockerignore        # Exclusión estricta de data/, .env, caches y harness local
├── app/
│   ├── shared/          # Contratos, cargador de configuración, SQLite WAL y backups online
│   ├── backend/         # Conectores, prefiltro $0, pipeline, observabilidad, router IA, CV y API
│   ├── frontend/        # Dashboard web (Vite + React + TypeScript + Tailwind + shadcn/ui)
│   ├── skills/          # 4 skills de producción de job-hunter para Hermes (opencode-go)
│   ├── hermes/          # CLI unificada, guard Telegram, digest, Career Optimizer y manifiestos
│   ├── examples/        # Plantillas genéricas vacías (config.yaml, master_facts, track)
│   └── tests/           # Tests automatizados (unit, smoke, fixtures de prueba, canaries)
├── scripts/             # init.sh, bootstrap-hermes.sh, backup-db.sh, check.sh, hooks y OpenAPI
├── .env.example         # Plantilla de variables de entorno (incluye PII solo por CLI)
└── pyproject.toml       # Entorno Python aislado (.venv/ vía uv)
```

## Arranque manual rápido (entornos aislados)

```bash
./scripts/init.sh
./scripts/install-hooks.sh
./scripts/bootstrap-hermes.sh
./scripts/check.sh
```

Para levantar el Dashboard Web + API local (sirve la SPA compilada en `app/frontend/dist/`):

```bash
uv run uvicorn app.backend.api.main:app --host 127.0.0.1 --port 8000
```

Para ejecutar la ingesta en modo prueba sin escribir en la base de datos:

```bash
uv run python -m app.hermes.cli ingest --dry-run
```

Para recalcular los puntajes léxicos (`lexical_score` y desglose) de ofertas ya guardadas sin tocar evaluaciones IA:

```bash
uv run python -m app.hermes.cli recalculate-scores
```

## Despliegue con Docker Compose, Observabilidad y Backups

Para correr el Dashboard Web + API junto con **Uptime Kuma v2** en un HomeLab 24/7:

```bash
docker compose up -d --build
```

- **Dashboard Web + API:** `http://127.0.0.1:8000` (monta `./data:/app/data` y `.env`).
- **Uptime Kuma v2:** `http://127.0.0.1:3001` — configurá un monitor HTTP en `http://job-hunter:8000/health/scrapers?strict=true` (HTTP `200` sano / `503` si falla algún conector habilitado) y opcionalmente `http://job-hunter:8000/health`.
- **Healthchecks.io (*dead-man's switch*):** definí `HEALTHCHECKS_PING_URL` en `.env` para recibir pings no bloqueantes (`/start`, éxito, `/fail`) en cada ingesta real (nunca en `--dry-run`, sin exponer la URL en logs).
- **Backups online seguros de SQLite WAL:** usá `./scripts/backup-db.sh` (o `uv run python -m app.hermes.cli backup-db`, también incluido como cron diario `job-hunter-db-backup`). Emplea `sqlite3.Connection.backup()`, valida `PRAGMA integrity_check`, aplica permisos `0600` y rota copias antiguas en `data/backups/`.
