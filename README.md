# job-hunter

Plataforma personal *self-hosted* y *human-in-the-loop* para búsqueda de empleo multi-portal, filtrado inteligente (\$0 + IA), tailoring de CVs anti-alucinación con RenderCV v2 y seguimiento de postulaciones para **1 a N perfiles profesionales dinámicos**.

> **Cero hardcoding:** el sistema arranca completamente en blanco (`0` perfiles). Toda configuración de país, idioma, moneda, portales y perfiles vive en `data/` y `.env` (excluidos de Git), creada dinámicamente por el usuario (vía Telegram con Hermes o editando YAML desde `app/examples/`).

## Estructura del producto

```text
.
├── app/
│   ├── shared/      # Contratos de datos, cargador de configuración y SQLite WAL
│   ├── backend/     # Conectores pluggables, prefiltro $0, pipeline, router IA, CV y API
│   ├── frontend/    # Dashboard web (Vite + React + TypeScript + Tailwind + shadcn/ui)
│   ├── skills/      # Skills de producción de job-hunter (Hermes / OpenCode)
│   ├── hermes/      # Integración de crons y bot de Telegram
│   ├── examples/    # Plantillas genéricas vacías (config.yaml, master_facts, track)
│   └── tests/       # Tests automatizados (unit, smoke, fixtures de prueba, canaries)
├── scripts/         # init.sh, check.sh e install-hooks.sh
├── .env.example     # Plantilla de variables de entorno (incluye PII solo por CLI)
└── pyproject.toml   # Entorno Python aislado (.venv/ vía uv)
```

## Arranque rápido (entornos aislados)

```bash
./scripts/init.sh
./scripts/install-hooks.sh
./scripts/check.sh
```

Para ejecutar la ingesta en modo prueba sin escribir en la base de datos:

```bash
uv run python -m app.backend.pipeline --dry-run
```
