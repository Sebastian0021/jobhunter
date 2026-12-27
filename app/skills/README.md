# Skills de Producción de job-hunter

Esta carpeta contiene exclusivamente las skills de runtime usadas por **job-hunter** y **Hermes Agent** en producción:

- `profile-onboarding/` — entrevista guiada por Telegram para mantener `data/profiles/master_facts.yaml` y `1..N` perfiles en `data/profiles/tracks/<slug>.yaml` (Fase 4).
- `ats-scorer/` — evaluación ATS y scoring A–F sobre ofertas prefiltradas (Fase 2).
- `cv-tailor-rendercv/` — adaptación de CV anti-alucinación para RenderCV v2 (Fase 2).
- `career-optimizer/` — análisis periódico de métricas reales con botones inline de aprobación en Telegram (Fase 4).
