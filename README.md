# job-hunter

Plataforma personal *self-hosted* y *human-in-the-loop* para búsqueda de empleo multi-portal, filtrado inteligente (\$0 + IA), tailoring de CVs anti-alucinación con RenderCV v2 y seguimiento de postulaciones para **1 a N perfiles profesionales dinámicos**.

> **Cero hardcoding:** el sistema arranca completamente en blanco (`0` perfiles). Toda configuración de país, idioma, moneda, portales y perfiles vive en `data/` y `.env` (excluidos de Git), creada dinámicamente por el usuario (vía Telegram con Hermes o editando YAML desde `app/examples/`).

## Instalación autónoma en 1 prompt (Hermes Agent)

Si usás **Hermes Agent** con suscripción **OpenCode Go (`opencode-go`)**, solo tenés que pasarle el link del repositorio y pedirle que siga [`INSTALL_AGENT.md`](INSTALL_AGENT.md):

> *"Hermes, instalá `<URL-de-este-repo>` siguiendo `INSTALL_AGENT.md`."*

Hermes clonará el proyecto, inicializará los entornos aislados, registrará las 4 skills en `~/.hermes/skills/`, configurará los crons y te pedirá únicamente las claves faltantes antes de iniciar el onboarding de tus perfiles por Telegram.

## Estructura del producto

```text
.
├── INSTALL_AGENT.md # Guía de instalación autónoma 1-prompt para Hermes Agent
├── app/
│   ├── shared/      # Contratos de datos, cargador de configuración y SQLite WAL
│   ├── backend/     # Conectores pluggables, prefiltro $0, pipeline, router IA, CV y API
│   ├── frontend/    # Dashboard web (Vite + React + TypeScript + Tailwind + shadcn/ui)
│   ├── skills/      # 4 skills de producción de job-hunter para Hermes (opencode-go)
│   ├── hermes/      # CLI unificada, guard Telegram, digest, Career Optimizer y manifiestos
│   ├── examples/    # Plantillas genéricas vacías (config.yaml, master_facts, track)
│   └── tests/       # Tests automatizados (unit, smoke, fixtures de prueba, canaries)
├── scripts/         # init.sh, bootstrap-hermes.sh, check.sh, generate-openapi-types.sh, install-hooks.sh
├── .env.example     # Plantilla de variables de entorno (incluye PII solo por CLI)
└── pyproject.toml   # Entorno Python aislado (.venv/ vía uv)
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
