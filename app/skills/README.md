# Skills de Producción de job-hunter

Esta carpeta contiene las skills oficiales de **job-hunter** para **Hermes Agent** (`opencode-go`) sobre la arquitectura multi-usuario YAML (`data/users/<user_id>/{user.yaml,master_facts.yaml,tracks/<slug>.yaml}`):

- `profile-onboarding/` — entrevista guiada en 3–4 rondas por Telegram para crear usuarios (`user create`), mantener `data/users/<user_id>/master_facts.yaml` (cero PII), `0..N` perfiles en `data/users/<user_id>/tracks/<slug>.yaml`, `data/config.yaml` y PII local por usuario en `.env`.
- `job-hunter-ops/` — protocolo operativo diario seguro para usuarios finales/familiares en Telegram (`top`, `stats`, `ingest`, `apply`, `reject`, `clean`, links obligatorios, confirmación previa y cero SQL en chat de usuario final).
- `ats-scorer/` — evaluación ATS **opcional bajo demanda** (A–F y 0–100); no es obligatoria para el ranking léxico diario (\$0).
- `cv-tailor-rendercv/` — adaptación de CV anti-alucinación (opcional por usuario/perfil según `cv_enabled`) validada *fail-closed* con `qa_cv_gate.py` y compilada offline con RenderCV v2.
- `career-optimizer/` — análisis periódico multi-usuario (`--user`) con sugerencias sobre `search_queries`, `experience_level`, `max_active_days` y `keyword_weights` mediante propuestas reversibles con botones inline en Telegram.
