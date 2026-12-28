# Skills de Producción de job-hunter

Esta carpeta contiene exclusivamente las 4 skills de runtime usadas por **job-hunter** y **Hermes Agent** (`opencode-go`) en producción, registradas en `~/.hermes/skills/job-hunter-<slug>/` mediante `./scripts/bootstrap-hermes.sh`:

- `profile-onboarding/` — entrevista guiada por Telegram para mantener `data/profiles/master_facts.yaml` (cero PII), `1..N` perfiles en `data/profiles/tracks/<slug>.yaml`, `data/config.yaml` y PII local en `.env` para RenderCV.
- `ats-scorer/` — evaluación ATS y scoring A–F sobre ofertas prefiltradas.
- `cv-tailor-rendercv/` — adaptación de CV anti-alucinación para validación *fail-closed* con `qa_cv_gate.py` y compilación PDF offline con RenderCV v2.
- `career-optimizer/` — análisis periódico de métricas reales con propuestas reversibles y botones inline de aprobación en Telegram validados contra `TELEGRAM_OWNER_USER_ID`.
