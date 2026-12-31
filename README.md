# job-hunter

Plataforma personal *self-hosted* y *human-in-the-loop* para búsqueda de empleo multi-portal y **multi-usuario (`0..N`)** con **formato único oficial YAML**, ranking léxico ponderado \$0 con desglose transparente, limpieza automática por fecha de publicación protegiendo el historial Kanban, búsqueda en vivo multi-perfil con logs **SSE**, editor visual **Mi Carrera** (con contacto local aislado y filtro por `tags`), y tailoring bilingüe de CVs (`ES`/`EN`/`Ambos`) de 1 página real con RenderCV v2 y vista previa \$0.

> **Cero hardcoding:** el sistema arranca completamente en blanco (`0` usuarios y `0` perfiles). Toda configuración de país, idioma, moneda, portales, usuarios y perfiles vive exclusivamente en `data/` y `.env` (excluidos de Git), creada dinámicamente por cada usuario desde Telegram con Hermes o editando YAML desde `app/examples/`.

## Arquitectura multi-usuario y ciclo de vida (YAML único)

- **Jerarquía en disco (`data/users/<user_id>/`):** cada persona tiene `user.yaml` (`cv_enabled`, `default_max_active_days`, `display_name`), `contact.yaml` (PII y redes sociales locales con permisos `0600`, nunca enviado a la IA), `master_facts.yaml` (banco verificable de carrera, cero PII, con `url` opcional en certificaciones) y `tracks/<slug>.yaml` (`0..N` perfiles de búsqueda con `purpose`, `is_default`, `enabled`, `experience_level`, `max_years_experience`, `max_active_days`, `cv_settings` e `ingestors`).
- **Una sola base SQLite WAL (`data/jobs.sqlite`):** comparte `jobs` para no duplicar scraping y aísla estrictamente `users`, `tracks`, `job_matches`, `applications` (incluyendo `cv_variants_json` para variantes `es`/`en` desde `004_cv_variants.sql`) y `permanent_rejects` por `user_id` (`001..004`).
- **PII y redes estrictamente aisladas:** se editan desde **Mi Carrera** en `data/users/<user_id>/contact.yaml` (`0600`), con fallback retrocompatible a `.env` (`USER_<USER_ID>_CANDIDATE_*` / `CANDIDATE_*`). Se inyectan únicamente de forma local/offline al compilar PDFs con RenderCV; jamás entran en `master_facts.yaml` ni en prompts a LLMs.
- **Conectores activos:** `computrabajo` (`httpx` + `BeautifulSoup`), `indeed_cffi` (`curl_cffi` con suplantación TLS real), `linkedin_guest` (HTML guest público solo lectura: exige `/jobs/view/<id>`, descarta `/company/`, aplica filtro temporal `f_TPR` y fallback JSON-LD), `aeok` (bolsas HTML tabulares con detección de email de contacto), además de `json_api`, `jobspy` y `apify`. `imap_eml` queda retirado del flujo operativo por defecto.
- **Ciclo de vida real de ofertas:** `clean_expired_jobs` evalúa `COALESCE(published_at, ingested_at)` contra `max_active_days`, purga ofertas vencidas ignoradas y **protege siempre el historial Kanban** (`shortlisted`, `prepared`, `applied`, `replied`, `interview`, `offer`, `archived`). Los rechazos definitivos se guardan en `permanent_rejects` por usuario para no reaparecer.

## Dashboard Web operativo

- **Identidad visual propia:** favicon SVG dedicado (`favicon.svg`) en la pestaña del navegador.
- **Pantalla *"¿Quién sos?"*:** selector de usuario sin contraseña pensado para red privada/HomeLab (persistido en `localStorage`) + tarjeta *"+ Nuevo usuario"* indicando iniciar onboarding con Hermes.
- **Búsqueda en vivo flexible multi-perfil (SSE):** botón **Buscar ofertas** que permite elegir **Perfil actual**, **Todos los perfiles activos** o **Elegir perfiles** (enviando `track_ids` a `POST /api/users/{user_id}/ingest/run`), combinado con todos los portales o uno puntual, lock anti-corridas simultáneas (`409`), barra de progreso y consola de logs en tiempo real (`GET /api/users/{user_id}/ingest/stream`).
- **Flujo diario de ofertas y descripción completa bajo demanda:** panel derecho fijo (`sticky`), filtros por texto/portal/antigüedad/puntaje mínimo, alta rápida de **oferta manual**, botón **Cargar descripción completa** (`POST /api/users/{user_id}/jobs/{job_id}/enrich`, trae texto completo vía `fetch_detail` y recalcula el puntaje léxico sin pisar evaluaciones IA), botón **Rechazar definitivamente** y copia de email de contacto (AEOK).
- **CVs bilingües (`ES` / `EN` / `Ambos`), 1 página real y links subrayados:** desde el detalle de oferta podés generar el CV en **Español**, **Inglés** o **Ambos** (con compuerta `qa_cv_gate` traducción-aware e inmutabilidad estricta de empresas, fechas, URLs, skills y métricas) y descargar cada variante (`PDF ES` / `PDF EN`) tanto desde el detalle como desde el **Kanban**. El motor verifica y compacta automáticamente el PDF para respetar `max_pages` (ej. `1` página real) y subraya links de redes y certificaciones cuando `underline_links` está activo.
- **Ajustes limpios, Propósito y vista previa \$0:** tarjeta superior de usuario sin controles duplicados, **Excepción para este perfil (CV PDF)** discreta, edición de **Propósito / Orientación (`purpose`)**, **Nombre visible**, **Condiciones y Respuestas Base** (`work_modes`, `salary_expectation`, `availability`, `form_answers`), **Configuración de CV PDF** (`max_pages`, `default_language`, `theme`, `underline_links`, `evidence_tags`) con botones **Ver / descargar CV de ejemplo (\$0)** (`GET /api/users/{user_id}/tracks/{track_id}/cv-preview.pdf`), reglas de experiencia/años, `max_active_days`, botón **Limpiar vencidas**, `dealbreakers`, `search_queries` y mapa `keyword_weights` (`-20..+20`) en **Palabras y Pesos** con recálculo instantáneo.
- **Mi Carrera:** tarjeta superior **Datos de Contacto y Redes (solo local para el PDF)** (`GET/PUT /api/users/{user_id}/contact` → `contact.yaml` `0600` aislado de la IA, con redes dinámicas como LinkedIn, GitHub, Portfolio o personalizadas), filtro visual por `tags`, y editor interactivo (`GET/PUT /api/users/{user_id}/master-facts`) para resúmenes, experiencias, proyectos, educación, **certificaciones con link opcional (`url`)**, idiomas y skills con asignación automática de `evidence_id` y bloqueo anti-PII.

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
│   ├── shared/          # Contratos, config multi-usuario YAML + contact.yaml, SQLite WAL (001..004) y backups
│   ├── backend/         # Conectores, prefiltro $0, ciclo de vida, SSE runner, IA, CV y API
│   ├── frontend/        # Dashboard web (Vite + React + TypeScript + Tailwind + shadcn/ui)
│   ├── skills/          # 5 skills oficiales de job-hunter para Hermes (opencode-go)
│   ├── hermes/          # CLI multi-usuario, guard Telegram, digest, Optimizer y manifiestos
│   ├── examples/        # Plantillas YAML genéricas (config, user, contact, master_facts, track)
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

## Actualizaciones seguras, Staging aislado y SemVer 2.0.0

- **Versionado SemVer 2.0.0 (`vMAJOR.MINOR.PATCH`):** cada release estable en `main` sincroniza `pyproject.toml`, `GET /health` (`version`), `CHANGELOG.md` (formato *Keep a Changelog*) y un tag limpio `vMAJOR.MINOR.PATCH` (sin sufijos) que dispara automáticamente `.github/workflows/release.yml` para publicar el GitHub Release.
  - **`PATCH`** (`0.9.0 → 0.9.1`): correcciones de bugs, UX/QA o tooling sin cambios de contrato.
  - **`MINOR`** (`0.9.0 → 0.10.0`): nuevas funciones o migraciones SQLite retrocompatibles.
  - **`MAJOR`** (`0.9.x → 1.0.0` / `1.x → 2.0.0`): hitos mayores o cambios que requieren confirmación explícita.
- **Actualización segura con backup y rollback (`scripts/update.sh`):**
  ```bash
  ./scripts/update.sh --check          # Muestra versión actual vs remota, tipo PATCH/MINOR/MAJOR y notas sin modificar nada
  ./scripts/update.sh                  # Crea backup WAL + snapshot SHA-256/0600, actualiza, compila, verifica integridad y hace rollback si algo falla
  ./scripts/update.sh --allow-major    # Autoriza explícitamente un salto MAJOR tras revisar Migration Notes
  ```
- **Entorno de pruebas / staging aislado (`scripts/run-staging.sh`):** levanta la rama actual en **`http://127.0.0.1:8001`** usando `.staging-data/` (completamente separado de `data/` en `:8000` y bloqueado para no escribir en producción):
  ```bash
  ./scripts/run-staging.sh             # Staging limpio en :8001 con .staging-data/
  ./scripts/run-staging.sh --copy-data # Clona snapshot WAL-safe de data/ a .staging-data/ antes de levantar :8001
  ```
