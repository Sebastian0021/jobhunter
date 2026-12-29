# job-hunter

Plataforma personal *self-hosted* y *human-in-the-loop* para búsqueda de empleo multi-portal y **multi-usuario (`0..N`)** con **formato único oficial YAML**, ranking léxico ponderado \$0 con desglose transparente, limpieza automática por fecha de publicación protegiendo el historial Kanban, búsqueda en vivo con logs **SSE**, editor visual **Mi Carrera** y tailoring de CVs anti-alucinación opcional con RenderCV v2.

> **Cero hardcoding:** el sistema arranca completamente en blanco (`0` usuarios y `0` perfiles). Toda configuración de país, idioma, moneda, portales, usuarios y perfiles vive exclusivamente en `data/` y `.env` (excluidos de Git), creada dinámicamente por cada usuario desde Telegram con Hermes o editando YAML desde `app/examples/`.

## Arquitectura multi-usuario y ciclo de vida (YAML único)

- **Jerarquía en disco (`data/users/<user_id>/`):** cada persona tiene `user.yaml` (`cv_enabled`, `default_max_active_days`, `display_name`), `master_facts.yaml` (banco verificable de carrera, cero PII) y `tracks/<slug>.yaml` (`0..N` perfiles de búsqueda con `is_default`, `enabled`, `experience_level`, `max_years_experience`, `max_active_days` e `ingestors`).
- **Una sola base SQLite WAL (`data/jobs.sqlite`):** comparte `jobs` para no duplicar scraping y aísla estrictamente `users`, `tracks`, `job_matches`, `applications` y `permanent_rejects` por `user_id` (`003_users.sql`).
- **PII aislada por usuario en `.env`:** variables `USER_<USER_ID>_CANDIDATE_*` (con fallback a `CANDIDATE_*`), usadas únicamente por CLI al compilar PDFs con RenderCV offline. Nunca entran en YAML, API ni prompts a LLMs.
- **Conectores activos:** `computrabajo` (`httpx` + `BeautifulSoup`), `indeed_cffi` (`curl_cffi` con suplantación TLS real), `linkedin_guest` (HTML guest público solo lectura: exige `/jobs/view/<id>`, descarta `/company/`, aplica filtro temporal `f_TPR` y fallback JSON-LD), `aeok` (bolsas HTML tabulares con detección de email de contacto), además de `json_api`, `jobspy` y `apify`. `imap_eml` queda retirado del flujo operativo por defecto.
- **Ciclo de vida real de ofertas:** `clean_expired_jobs` evalúa `COALESCE(published_at, ingested_at)` contra `max_active_days`, purga ofertas vencidas ignoradas y **protege siempre el historial Kanban** (`shortlisted`, `prepared`, `applied`, `replied`, `interview`, `offer`, `archived`). Los rechazos definitivos se guardan en `permanent_rejects` por usuario para no reaparecer.

## Dashboard Web operativo

- **Pantalla *"¿Quién sos?"*:** selector de usuario sin contraseña pensado para red privada/HomeLab (persistido en `localStorage`) + tarjeta *"+ Nuevo usuario"* indicando iniciar onboarding con Hermes.
- **Búsqueda en vivo (SSE):** botón **Buscar ofertas** (todos los portales o uno puntual) con lock anti-corridas simultáneas (`409`), barra de progreso y consola de logs en tiempo real (`POST /api/users/{user_id}/ingest/run` + `GET /api/users/{user_id}/ingest/stream`).
- **Flujo diario de ofertas:** panel derecho fijo (`sticky`), filtros por texto/portal/antigüedad/puntaje mínimo, alta rápida de **oferta manual**, botón **Rechazar definitivamente**, copia de email de contacto (AEOK) y acciones de CV/IA secundarias condicionadas a `cv_enabled`.
- **Filtros y Pesos (self-service):** switches de usuario (`cv_enabled`, `default_max_active_days`), perfil (`enabled`, `is_default`, portales activos), reglas de experiencia/años, `max_active_days`, botón **Limpiar vencidas**, `dealbreakers`, `search_queries` y mapa `keyword_weights` (`-20..+20`) en **Palabras y Pesos** con recálculo instantáneo.
- **Mi Carrera:** pestaña visual e interactiva (`GET/PUT /api/users/{user_id}/master-facts`) para crear, editar y quitar resúmenes, experiencias, proyectos, educación, certificaciones, idiomas y skills con asignación automática de `evidence_id` y bloqueo anti-PII.

## Instalación autónoma en 1 prompt (Hermes Agent)

Si usás **Hermes Agent** con suscripción **OpenCode Go (`opencode-go`)**, solo tenés que pasarle el link del repositorio y pedirle que siga [`INSTALL_AGENT.md`](INSTALL_AGENT.md):

> *"Hermes, instalá `<URL-de-este-repo>` siguiendo `INSTALL_AGENT.md`."*

Hermes clonará el proyecto, inicializará los entornos aislados, registrará las 4 skills automáticas en `~/.hermes/skills/` (más la 5ª skill `job-hunter-ops` en `app/skills/` para perfiles bloqueados de usuarios finales), configurará los crons y te pedirá únicamente las claves faltantes antes de iniciar el onboarding de tus usuarios y perfiles por Telegram.

## Estructura del producto

```text
.
├── INSTALL_AGENT.md     # Guía de instalación autónoma 1-prompt para Hermes Agent
├── Dockerfile           # Imagen multi-stage (React SPA + FastAPI + Typst offline no-root)
├── docker-compose.yml   # Stack self-hosted: job-hunter + Uptime Kuma v2
├── .dockerignore        # Exclusión estricta de data/, .env, caches y harness local
├── app/
│   ├── shared/          # Contratos, config multi-usuario YAML, SQLite WAL (001..003) y backups
│   ├── backend/         # Conectores, prefiltro $0, ciclo de vida, SSE runner, IA, CV y API
│   ├── frontend/        # Dashboard web (Vite + React + TypeScript + Tailwind + shadcn/ui)
│   ├── skills/          # 5 skills oficiales de job-hunter para Hermes (opencode-go)
│   ├── hermes/          # CLI multi-usuario, guard Telegram, digest, Optimizer y manifiestos
│   ├── examples/        # Plantillas YAML genéricas (config.yaml, user.yaml, master_facts, track)
│   └── tests/           # Tests automatizados (unit, smoke, fixtures, canaries)
├── scripts/             # init.sh, bootstrap-hermes.sh, backup-db.sh, check.sh, hooks y OpenAPI
├── .env.example         # Plantilla de variables de entorno (PII por usuario solo por CLI)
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

Comandos frecuentes de la CLI multi-usuario:

```bash
uv run python -m app.hermes.cli user list
uv run python -m app.hermes.cli user create --user-id <id> --display-name "<Nombre>"
uv run python -m app.hermes.cli ingest --user <id> --dry-run
uv run python -m app.hermes.cli ingest --user <id> --ingestor linkedin
uv run python -m app.hermes.cli clean --user <id>
uv run python -m app.hermes.cli top --user <id>
uv run python -m app.hermes.cli stats --user <id>
uv run python -m app.hermes.cli recalculate-scores --user <id>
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
