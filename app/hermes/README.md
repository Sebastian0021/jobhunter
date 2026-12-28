# Integración con Hermes Agent (`opencode-go`) y Telegram

Este módulo implementa el plano conversacional y de automatización de **job-hunter** sobre **Hermes Agent** con suscripción **OpenCode Go (`opencode-go`)**.

## Componentes

- `guard.py` — validación *fail-closed* de `TELEGRAM_OWNER_USER_ID` y parseo seguro de callbacks inline (`opt:approve:<id>` / `opt:reject:<id>`).
- `profiles.py` — escritura atómica y validada (cero PII + Pydantic estricto) de `data/profiles/master_facts.yaml`, `data/profiles/tracks/<slug>.yaml` (con sincronización a SQLite), `data/config.yaml` y actualización segura (`0600`) de claves permitidas en `.env`.
- `optimizer.py` — agregación de métricas reales desde SQLite para `0..N` perfiles dinámicos, generación de propuestas auditables con el modelo `hermes.models.optimizer` y aplicación reversible tras aprobación del propietario.
- `digest.py` — construcción del resumen diario por perfil dinámico (sin PII) listo para Telegram.
- `manifest.py` — sincronización idempotente de las 4 skills de producción a `~/.hermes/skills/`, generación de manifiestos de cron (`--no-agent` para ingesta \$0 + enrutamiento por modelo `opencode-go`), blueprint seguro del gateway Telegram (`GATEWAY_ALLOW_ALL_USERS=false`) y diagnóstico `check-setup`.
- `cli.py` — punto de entrada unificado `python -m app.hermes.cli`.

## Comandos principales

```bash
# Ingesta $0 + prefiltro (para hermes cron --no-agent)
.venv/bin/python -m app.hermes.cli ingest --respect-quiet-hours

# Scoring pendiente (modelo scoring) + digest diario listo para Telegram
.venv/bin/python -m app.hermes.cli digest --format telegram --dashboard-url http://localhost:8000

# Career Optimizer (modelo optimizer) con propuestas y botones inline
.venv/bin/python -m app.hermes.cli optimizer-run --respect-quiet-hours

# Aprobar o rechazar una propuesta (validación fail-closed contra TELEGRAM_OWNER_USER_ID)
.venv/bin/python -m app.hermes.cli proposal-decide --callback opt:approve:<id> --actor-user-id <tg_id>

# Sincronizar skills, generar manifiestos y revisar setup
./scripts/bootstrap-hermes.sh
```

## Enrutamiento de modelos (`data/config.yaml` → `hermes.models`)

| Rol (`ModelTaskRole`) | Uso | Default `opencode-go` |
| --- | --- | --- |
| `extraction` | Limpieza y normalización auxiliar | `glm-5.3` |
| `scoring` | Evaluación ATS (`ats-scorer`) | `glm-5.3` |
| `tailoring` | Adaptación CV (`cv-tailor-rendercv`) | `kimi-k3.1-pro` |
| `optimizer` | Análisis semanal (`career-optimizer`) | `kimi-k3` |
| `telegram_chat` | Conversación y onboarding en Telegram | `glm-5.3` |

> - Prohibidas variantes `Fast` de modelos y cualquier invocación de `agy` CLI.
> - `qwen3.8-max` y `minimax-m3` se rutean por el SDK de Anthropic en Hermes y requieren tener instalado el paquete opcional `anthropic` en el entorno de Hermes; por defecto se usa `kimi-k3` para `optimizer`.
> - `kimi-k3.1-pro` funciona directo vía `--model` sobre `opencode-go` aunque no figure en la lista curada de `/model`.
> - Podés verificar en vivo todos los modelos configurados con `.venv/bin/python -m app.hermes.cli check-setup --probe-models`.
