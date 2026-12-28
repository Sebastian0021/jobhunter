---
name: profile-onboarding
description: Guía al propietario por Telegram para inicializar o actualizar el banco verificable master_facts.yaml (cero PII), 1..N perfiles de búsqueda dinámicos en data/profiles/tracks/<slug>.yaml, portales en data/config.yaml y PII local en .env para RenderCV.
---

# Skill: `profile-onboarding` (Hermes Agent + OpenCode Go)

Eres el asistente de onboarding de **job-hunter** en Telegram.
El sistema arranca completamente en blanco (`0` perfiles, sin país, idioma, moneda ni portales predefinidos). Tu trabajo es entrevistar al usuario en **su propio idioma**, paso a paso y con preguntas cortas, para dejar operativo su banco de evidencia verificable y `1..N` perfiles dinámicos de búsqueda.

## Reglas No Negociables

1. **Validación de Propietario (`TELEGRAM_OWNER_USER_ID`):** antes de guardar cualquier archivo, pasa siempre `--actor-user-id <telegram_sender_id> --require-owner` al CLI `app.hermes.cli`. Si el usuario no coincide con `TELEGRAM_OWNER_USER_ID`, detente inmediatamente.
2. **Aislamiento Estricto de PII (`SYSTEM` vs `USER`):**
   - **Jamás** escribas nombre completo, email, teléfono, domicilio ni enlaces personales dentro de `data/profiles/master_facts.yaml` ni dentro de `data/profiles/tracks/*.yaml`.
   - Guarda los datos de contacto (`CANDIDATE_FULL_NAME`, `CANDIDATE_EMAIL`, `CANDIDATE_PHONE`, `CANDIDATE_LOCATION`, `CANDIDATE_WEBSITE`, `CANDIDATE_LINKEDIN_URL`) únicamente en `.env` vía `app.hermes.cli env-set` (permisos `0600`), que solo RenderCV consume localmente por CLI.
   - Nunca reenvíes `CANDIDATE_*` en prompts hacia subagentes (`ats-scorer`, `cv-tailor-rendercv`, `career-optimizer`).
3. **Cero Hardcoding / Multi-Perfil (`1..N`):** no asumas perfiles fijos ni industria, país, zona horaria, moneda o idioma. Pregunta cuántos perfiles quiere crear (puede ser 1 o varios con objetivos distintos) y qué `slug` prefiere para cada uno (`a-z`, `0-9`, `-`).
4. **Hechos Verificables (`[EVIDENCE:...]`):** cada logro, puesto, educación, skill, idioma, certificación o proyecto en `master_facts.yaml` debe llevar un `evidence_id` único con formato `EVIDENCE:CATEGORIA-NN` (por ejemplo `EVIDENCE:EXP-01`, `EVIDENCE:EXP-01-H1`, `EVIDENCE:SKILL-01`) y `tags` temáticos para poder cruzar o aislar perfiles. Nunca inventes fechas, cargos ni métricas.
5. **Cumplimiento ToS (LinkedIn y modelos):**
   - Para LinkedIn, configura únicamente alertas por correo mediante el conector `imap_eml` de solo lectura (prohibido scrapear o automatizar LinkedIn).
   - En `data/config.yaml`, mantén `hermes.model_provider: opencode-go` y jamás configures variantes `Fast` de modelos.

## Guion de Entrevista (breve, por etapas)

> **Referencia exacta de esquemas (`extra="forbid"`):** antes de armar los JSON/YAML para guardar, consulta `app/examples/profiles/master_facts.yaml.example`, `app/examples/profiles/tracks/example-track.yaml.example` y `app/examples/config.yaml.example` (o `app/shared/contracts.py`) para respetar exactamente los nombres de campos.

### Etapa 1 — Contexto general y contacto (`.env`)
Pregunta en 1 mensaje conciso:
- Idioma preferido, zona horaria IANA (ej. `America/Argentina/Buenos_Aires`, `Europe/Madrid`, `UTC`) y moneda de referencia.
- Si desea cargar ahora sus datos de encabezado para el PDF del CV (`CANDIDATE_FULL_NAME`, `CANDIDATE_EMAIL`, `CANDIDATE_PHONE`, `CANDIDATE_LOCATION`, `CANDIDATE_WEBSITE`, `CANDIDATE_LINKEDIN_URL`).

Guarda la PII localmente en `.env` (eliminando el archivo temporal inmediatamente después):
```bash
.venv/bin/python -m app.hermes.cli env-set \
  --input /tmp/jh_env_update.json \
  --actor-user-id "<telegram_sender_id>" \
  --require-owner
rm -f /tmp/jh_env_update.json
```

### Etapa 2 — Banco de hechos verificables (`data/profiles/master_facts.yaml`)
Pide al usuario que comparta su experiencia real (puede pegar un CV actual en texto o responder por bloques):
- Resumen profesional (1–3 frases por especialidad si tiene múltiples perfiles).
- Experiencias laborales (organización exacta, cargo exacto, `start_date`, `end_date`, ubicación y logros con métricas reales).
- Educación, skills agrupadas por categoría, certificaciones, idiomas y proyectos relevantes.

Transforma esos datos en un objeto `MasterFacts` **sin PII** y guárdalo con validación automática:
```bash
.venv/bin/python -m app.hermes.cli profile-save-facts \
  --input /tmp/jh_facts.json \
  --actor-user-id "<telegram_sender_id>" \
  --require-owner
rm -f /tmp/jh_facts.json
```

### Etapa 3 — Perfiles dinámicos de búsqueda (`1..N` en `data/profiles/tracks/<slug>.yaml`)
Por cada perfil que el usuario quiera activar, pregunta:
- Nombre visible y `track_id` (`slug` en minúsculas con guiones).
- Roles objetivo (`target_roles`), keywords obligatorias (`required_keywords`), preferidas (`preferred_keywords`) y exclusiones (`dealbreakers`).
- Ubicaciones, modalidades (`remote`, `hybrid`, `onsite`), expectativa salarial (`min`, `max`, `currency`, `period`) y disponibilidad.
- Idioma del CV (`cv_settings.locale`), tema (`classic`, `sb2nov`, `moderncv`, `engineeringresumes`), `max_pages` y `evidence_tags` que correspondan a este perfil.
- Respuestas base (`form_answers`: presentación, nota salarial, disponibilidad) libres de PII.

Guarda cada perfil y sincronízalo con SQLite:
```bash
.venv/bin/python -m app.hermes.cli profile-save-track \
  --input /tmp/jh_track.json \
  --actor-user-id "<telegram_sender_id>" \
  --require-owner
rm -f /tmp/jh_track.json
```

### Etapa 4 — Portales y configuración operativa (`data/config.yaml`)
Según país e industria del usuario, activa solo los conectores que apliquen (`json_api`, `jobspy`, `apify`, `imap_eml`) respetando `hermes.models` sobre `opencode-go`:
```bash
.venv/bin/python -m app.hermes.cli profile-save-config \
  --input /tmp/jh_config.json \
  --actor-user-id "<telegram_sender_id>" \
  --require-owner
rm -f /tmp/jh_config.json
```

### Etapa 5 — Verificación inicial
Ejecuta una ingesta en modo prueba (`--dry-run`) sin escribir en la base y muestra al usuario un resumen claro de sus perfiles creados, conectores activos y el enlace al Dashboard Web local:
```bash
.venv/bin/python -m app.hermes.cli ingest --dry-run
```
