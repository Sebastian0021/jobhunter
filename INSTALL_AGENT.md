# Guía de Instalación Autónoma para Agentes IA (`INSTALL_AGENT.md`)

> **Uso previsto:** diseñado para que un usuario diga simplemente *"Hermes, instalá `<URL-del-repositorio>`"* y el agente deje **job-hunter** operativo de forma segura, idempotente y sin pedir pasos innecesarios.

## Reglas de Seguridad Obligatorias para el Agente Instalador

1. **Nunca sobrescribas datos existentes:** no pises `.env`, `data/config.yaml`, `data/jobs.sqlite` ni `data/users/` si ya existen.
2. **Formato único oficial YAML:** toda configuración de usuarios, bancos de carrera y perfiles vive exclusivamente en YAML (`data/config.yaml` y `data/users/<user_id>/{user.yaml,master_facts.yaml,tracks/<slug>.yaml}`). Los datos personales y redes se guardan aparte en `data/users/<user_id>/contact.yaml` (`0600`). No crees ni mantengas adaptadores JSON paralelos.
3. **Aislamiento de entornos:** todas las dependencias viven dentro del repositorio (`.venv/` vía `uv` y `app/frontend/node_modules/` vía `pnpm`). No instales paquetes globales de Python ni Node.
4. **Cero PII en LLMs o YAML de carrera:** los datos personales y redes de cada usuario viven únicamente en `data/users/<user_id>/contact.yaml` (permisos `0600`, editable desde **Mi Carrera** en el Dashboard), con fallback retrocompatible a variables `USER_<USER_ID>_CANDIDATE_*` / `CANDIDATE_*` en `.env` (`0600`) para inyección local en RenderCV. Nunca los escribas en `user.yaml`, `master_facts.yaml` ni `tracks/*.yaml`, ni los incluyas en prompts enviados a modelos.
5. **Cumplimiento ToS y runtime:**
   - Runtime IA unificado en **Hermes Agent** con proveedor `opencode-go` (`OPENCODE_GO_API_KEY`).
   - Prohibidas variantes `Fast` de modelos y prohibido invocar `agy` CLI.
   - Para LinkedIn, usar únicamente el conector guest público `linkedin_guest` (lectura HTML pública sin login, cookies ni automatización de navegador; exige `/jobs/view/<id>`, descarta `/company/`, usa `f_TPR` y fallback JSON-LD; prohibido *auto-apply*). `imap_eml` queda retirado del flujo operativo por defecto.
6. **Bloqueo *fail-closed* de Telegram:** configura siempre `TELEGRAM_ALLOWED_USERS=${TELEGRAM_OWNER_USER_ID}` y `GATEWAY_ALLOW_ALL_USERS=false`.

---

## Paso 1 — Verificar herramientas base, prueba funcional de Hermes y clonar el repositorio

Verifica que existan `git`, `uv` y `pnpm` (y opcionalmente `docker` + `docker compose` para Uptime Kuma v2 / contenedores):

```bash
command -v git uv pnpm
```

Si usás **OpenCode Go (`opencode-go`)**, validá con una **prueba funcional real** que tu instalación de Hermes responde correctamente (no compares números de versión, porque las tags de Hermes siguen fechas `vYYYY.M.D` y `update --check` en canal `stable` puede no reflejar commits de `main`):

```bash
hermes chat --provider opencode-go -m glm-5.3 --quiet -q "Responde solo: OK"
# Resultado esperado: OK
```

Clona el repositorio (o actualízalo si ya existe en el destino elegido):

```bash
git clone <URL-DEL-REPO> job-hunter
cd job-hunter
```

---

## Paso 2 — Inicializar entornos aislados y bootstrap de Hermes (idempotente)

Ejecuta ambos scripts en orden. Ninguno sobrescribe `.env` ni `data/` existentes:

```bash
./scripts/init.sh
./scripts/bootstrap-hermes.sh
```

Qué hace esto automáticamente:
- Crea `.venv/` con `uv` e instala dependencias Python (incluyendo `rendercv[full]` y caché Typst 100% offline en `.venv/share/typst-cache/`).
- Instala `app/frontend/node_modules/` con `pnpm` y compila el Dashboard Web en `app/frontend/dist/`.
- Crea `.env` desde `.env.example` y `data/config.yaml` desde `app/examples/config.yaml.example` (solo si no existían).
- Copia (modo `copy`, no symlinks, para que `Path.rglob("SKILL.md")` de Hermes las descubra) las 4 skills sincronizadas en `${HERMES_HOME:-$HOME/.hermes}/skills/job-hunter-*` y los 2 scripts *zero-token* en `${HERMES_HOME:-$HOME/.hermes}/scripts/job-hunter-{ingest,db-backup}.sh`:
  - `job-hunter-profile-onboarding` — entrevista guiada en 3–4 rondas para dar de alta usuarios (`data/users/<user_id>/`), `contact.yaml` (`0600`), `master_facts.yaml` (con `url` opcional en certificaciones) y `tracks/<slug>.yaml` (incluyendo repreguntas de `purpose` y `cv_settings`).
  - `job-hunter-ats-scorer` — evaluación ATS **opcional bajo demanda** (no es obligatoria para el ranking léxico diario \$0).
  - `job-hunter-cv-tailor-rendercv` — tailoring bilingüe (`ES`/`EN`/`Ambos`) anti-alucinación **opcional por usuario/perfil** según `cv_enabled`, con verificación de páginas (`max_pages`), compactación automática y links subrayados.
  - `job-hunter-career-optimizer` — optimización periódica multi-usuario (`--user`) sobre `search_queries`, `experience_level`, `max_active_days` y `keyword_weights`.
  - *(Además, en `app/skills/job-hunter-ops/` se incluye la 5ª skill **`job-hunter-ops`** pensada para instalarse de forma aislada en perfiles Hermes dedicados y bloqueados de usuarios no técnicos en Telegram: `top`, `stats`, `ingest`, `apply`, `reject`, `clean`, links obligatorios, confirmación previa y cero SQL.)*
- Genera `data/hermes/cron-manifest.json` y `data/hermes/telegram-gateway.json` leyendo los modelos configurados en `data/config.yaml`.

---

## Paso 3 — Diagnosticar y pedir únicamente variables faltantes

Ejecuta el diagnóstico (nunca imprime secretos ni PII):

```bash
.venv/bin/python -m app.hermes.cli check-setup
```

Revisa `missing_required_env`:
- `OPENCODE_GO_API_KEY`: clave de la suscripción OpenCode Go.
- `TELEGRAM_OWNER_USER_ID`: ID numérico de Telegram del propietario (nunca un `@username`).

> **Nota sobre `TELEGRAM_BOT_TOKEN`:** el runtime de **job-hunter** no habla directamente con la API de Telegram, por lo que `TELEGRAM_BOT_TOKEN` **no** es requerido en el `.env` del repositorio (solo se configura en `${HERMES_HOME:-$HOME/.hermes}/.env` para el gateway de Hermes en el Paso 4).

> **Nota sobre modelos de `opencode-go`:** el enrutamiento por defecto usa `glm-5.3`, `kimi-k3` (`optimizer`) y `kimi-k3.1-pro` (`tailoring`, que funciona directo vía `--model` aunque no aparezca en la lista curada de `/model`). Si el usuario elige `qwen3.8-max` o `minimax-m3`, Hermes los rutea por el SDK de Anthropic y requiere tener instalado el extra opcional `anthropic` en el entorno de Hermes. Podés verificar en vivo todos los modelos configurados en `data/config.yaml` con:
> ```bash
> .venv/bin/python -m app.hermes.cli check-setup --probe-models
> ```

Pide al usuario **únicamente** los valores que falten en `missing_required_env` (y pregúntale si desea cargar ahora los campos opcionales de `missing_optional_pii_env` para el encabezado de sus PDFs o `HEALTHCHECKS_PING_URL` para monitoreo *dead-man's switch* de la ingesta).

Guarda los valores entregados usando `env-set` (escribe atómicamente con permisos `0600` y lista blanca de claves) y borra inmediatamente el archivo temporal:

```bash
.venv/bin/python -m app.hermes.cli env-set --input /tmp/jh_env.json
rm -f /tmp/jh_env.json
```

---

## Paso 4 — Configurar Telegram Gateway y registrar crons en Hermes

1. Inspecciona el blueprint seguro del gateway (sin secretos en claro):
   ```bash
   .venv/bin/python -m app.hermes.cli gateway-config
   ```
   Asegura en `${HERMES_HOME:-$HOME/.hermes}/.env` (archivo de entorno de Hermes, **no** el `.env` de este repo) que:
   - `OPENCODE_GO_API_KEY` apunte a la suscripción OpenCode Go.
   - `TELEGRAM_BOT_TOKEN` contenga el token del bot creado en `@BotFather` (usado por el gateway de Hermes).
   - `TELEGRAM_ALLOWED_USERS` contenga exclusivamente el valor numérico de `TELEGRAM_OWNER_USER_ID`.
   - `GATEWAY_ALLOW_ALL_USERS=false`.

2. Registra los 4 crons definidos en `data/hermes/cron-manifest.json` respetando el enrutamiento de modelos de `data/config.yaml` (`hermes.models`: `extraction`, `scoring`, `tailoring`, `optimizer`, `telegram_chat` sobre `opencode-go`).
   - **Forma recomendada para Hermes Agent:** lee `data/hermes/cron-manifest.json` y crea cada job usando tu herramienta nativa `schedule_cronjob` (garantiza compatibilidad exacta con tu versión de Hermes), pasando `no_agent: true` + `script` (`job-hunter-ingest.sh` / `job-hunter-db-backup.sh` en `~/.hermes/scripts/`) para los jobs de 0 tokens, y `provider`, `model`, `skills`, `deliver`, `prompt` para los jobs de agente.
   - **Alternativa CLI:**
     ```bash
     ./scripts/bootstrap-hermes.sh --apply-crons
     ```
   - `job-hunter-ingest`: modo `--no-agent` (0 tokens) vía `~/.hermes/scripts/job-hunter-ingest.sh`, ejecuta ingesta y prefiltro \$0 (y envía pings `/start`, éxito o `/fail` a `HEALTHCHECKS_PING_URL` si está configurado).
   - `job-hunter-daily-digest`: entrega el resumen diario por usuario/perfil en Telegram (`ats-scorer` es opcional y solo bajo demanda).
   - `job-hunter-career-optimizer`: análisis semanal multi-usuario con skill `job-hunter-career-optimizer` (modelo `optimizer`) y botones inline de aprobación validados contra `TELEGRAM_OWNER_USER_ID`.
   - `job-hunter-db-backup`: modo `--no-agent` (0 tokens) vía `~/.hermes/scripts/job-hunter-db-backup.sh`, ejecuta respaldo online seguro de SQLite WAL (`sqlite3.Connection.backup()` + `PRAGMA integrity_check` + rotación).

---

## Paso 5 — Levantar el Dashboard Web + API y Observabilidad

Elige el modo de despliegue según el entorno del usuario:

### Opción A — Ejecución local aislada (`.venv/` + `uvicorn`) — *Recomendada cuando Hermes corre en el mismo host*

Arranca el servidor FastAPI (sirve tanto `/api/*` como la SPA compilada en `app/frontend/dist/`, y puede invocar directamente al binario `hermes` del host cuando el usuario usa acciones opcionales de IA):

```bash
.venv/bin/uvicorn app.backend.api.main:app --host 127.0.0.1 --port 8000
```

### Opción B — Docker Compose + Uptime Kuma v2

Levanta el contenedor multi-stage de **job-hunter** (estáticos React + FastAPI + caché Typst offline pre-calentada + usuario no-root) junto con **Uptime Kuma v2** montando `./data` y `.env`:

```bash
docker compose up -d --build
# (o bien: ./scripts/bootstrap-hermes.sh --docker)
```

> **Nota sobre botones IA en Docker:** el contenedor `job-hunter` no incluye el binario `hermes` instalado adentro. En modo Docker funcionan el Dashboard multi-usuario (*"¿Quién sos?"*), la búsqueda en vivo **SSE**, la limpieza automática, **Mi Carrera**, **Filtros y Pesos**, el Kanban, las ofertas manuales, la descarga de PDFs ya generados, los crons del host (que comparten `./data`), los backups y Uptime Kuma.

- Dashboard Web + API: `http://127.0.0.1:8000`
- Uptime Kuma v2: `http://127.0.0.1:3001`
  - Agrega un monitor HTTP(s) apuntando a `http://job-hunter:8000/health/scrapers?strict=true` (retorna HTTP `200` cuando todos los conectores habilitados están sanos y HTTP `503` cuando alguno falla).
  - Opcionalmente agrega un monitor de liveness en `http://job-hunter:8000/health`.

Verifica liveness y estado de conectores en cualquiera de los dos modos:

```bash
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/health/scrapers
```

Para disparar un respaldo manual seguro de la base SQLite WAL en cualquier momento (nunca copies `.sqlite`/`-wal` crudos):

```bash
./scripts/backup-db.sh
```

---

## Paso 6 — Iniciar el Onboarding en Telegram (`0 → 1..N` usuarios y perfiles)

Una vez que `check-setup` reporte `"next_step": "run_telegram_onboarding"` (o `"ready"`):
1. Abre conversación con el propietario en Telegram usando la skill **`job-hunter-profile-onboarding`**.
2. Construye mediante entrevista guiada de 3–4 rondas (en el idioma del usuario):
   - `data/users/<user_id>/user.yaml` (`display_name`, `cv_enabled`, `default_max_active_days`; o vía `.venv/bin/python -m app.hermes.cli user create ...`).
   - `data/users/<user_id>/contact.yaml` opcional (`0600`, aislado de la IA: nombre, email, teléfono, ubicación, website y `social_networks`, editable luego desde **Mi Carrera**).
   - `data/users/<user_id>/master_facts.yaml` (hechos verificables `[EVIDENCE:...]`, cero PII, `url` opcional en certificaciones; editable luego en **Mi Carrera** con filtro por `tags`).
   - `1..N` perfiles dinámicos en `data/users/<user_id>/tracks/<slug>.yaml` (incluyendo `purpose` / orientación estratégica, `is_default`, `experience_level`, `max_years_experience`, `max_active_days`, `enforce_locations`, `search_queries`, `dealbreakers`, `cv_settings` con `default_language`/`max_pages`/`underline_links`/`evidence_tags` y `lexical_scoring.keyword_weights`).
   - Conectores activos en `data/config.yaml` según país e industria del usuario (`computrabajo`, `indeed_cffi`, `linkedin_guest`, `aeok`, etc.).
3. Confirma con una prueba en seco sin escribir en base:
   ```bash
   .venv/bin/python -m app.hermes.cli user list
   .venv/bin/python -m app.hermes.cli ingest --user <user_id> --dry-run
   ```
4. Entrega al usuario el enlace al Dashboard Web (`http://127.0.0.1:8000`), donde elegirá su perfil en **"¿Quién sos?"** y podrá:
   - Disparar **Buscar ofertas** con selección flexible (**Perfil actual**, **Todos los perfiles activos** o **Elegir perfiles**), barra de progreso y logs en tiempo real (**SSE**).
   - Pulsar **Cargar descripción completa** (`POST /enrich`) para traer el texto completo bajo demanda y recalcular el puntaje léxico sin pisar evaluaciones IA.
   - Generar CVs bilingües (**Español**, **Inglés** o **Ambos**) con 1 página real y links subrayados, y descargar `PDF ES` / `PDF EN` desde el detalle o el **Kanban**.
   - Previsualizar gratis su plantilla con **Ver / descargar CV de ejemplo (\$0)** (`cv-preview.pdf`).
   - Limpiar ofertas vencidas protegiendo el historial Kanban (`clean --user <user_id>` o botón **Limpiar vencidas**).
   - Rechazar ofertas definitivamente (`permanent_rejects`) o cargar ofertas manuales.
   - Gestionar **Datos de Contacto y Redes** (`contact.yaml`), certificaciones con link, filtro por `tags` y banco maestro en **Mi Carrera**.
   - Editar **Propósito / Orientación**, **Condiciones y Respuestas Base**, **Configuración de CV PDF**, reglas de experiencia y pesos en **Ajustes / Filtros y Pesos** (sección **Palabras y Pesos**, o por CLI con `recalculate-scores --user <user_id>`).
   - Operar consultas diarias seguras desde Telegram mediante la skill **`job-hunter-ops`**.
