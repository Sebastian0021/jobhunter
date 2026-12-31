# Registro de cambios

Todos los cambios relevantes de **job-hunter** se documentan en este archivo.

El formato está basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/)
y el proyecto sigue [Versionado Semántico 2.0.0](https://semver.org/lang/es/)
utilizando tags limpios (`vMAJOR.MINOR.PATCH`).

## [Sin publicar]

## [0.10.0] - 2026-12-31

### Agregado
- **Zonas inteligentes atómicas (`app/shared/locations.py`):** 3 bloques componibles (`caba`, `gba`, `remoto-argentina`) con alias legacy retrocompatibles (`buenos-aires-amba`, `Buenos Aires`, `AMBA`), filtrado automático de tokens no geográficos (`híbrido`, `presencial`, etc.), `canonicalize_locations()` en API/YAML, `location_presets[*].synonyms` en OpenAPI, expansión de sinónimos en `prefilter.py` y traducción automática por motor (`computrabajo`, `indeed_cffi`, `linkedin_guest`).
- **Consolidación automática en Indeed:** cuando `caba` y `gba` están activos juntos, el conector emite una sola búsqueda `"Buenos Aires"` sin duplicar consultas, con nota informativa en la interfaz.
- **Reinicio automático y verificación `/health.version` en `scripts/update.sh`:** soporte para `--restart-mode auto|systemd|docker|uvicorn|none`, `--health-url`, variables `JOBHUNTER_RESTART_CMD`, `JOBHUNTER_SYSTEMD_SERVICE`, `JOBHUNTER_PID_FILE` y `JOBHUNTER_HEALTH_URL`, con rollback automático ante timeout o versión incorrecta tras el reinicio.
- **Actualizaciones en 1 click desde el Dashboard:** módulo `app/backend/api/update_manager.py`, endpoints `GET /api/system/updates/check`, `POST /api/system/updates/apply` y `GET /api/system/updates/status` con lock anti-concurrencia (`409`), guardia `allow_major` y runner desacoplado, más botón **Buscar actualizaciones** en `TopBar` con indicador visual y diálogo `UpdateDialog` con logs en vivo y recarga automática tras el reinicio.
- **Resiliencia ante HTTP `429` y `503` en `html_common.py` y `linkedin_ingestor.py`:** soporte para `Retry-After` acotado, backoff exponencial con jitter y corte temprano tras bloqueos consecutivos de rate-limit, con trazabilidad en `pipeline.py`, `scraper_runs` y eventos SSE `ingestor_done`.
- **Soporte de `## [Sin publicar]` en `app/shared/update_verify.py`:** el extractor de notas reconoce tanto `## [Sin publicar]` como `## [Unreleased]`.

### Cambiado
- **Releases y notas de parches 100% en español:** traducción completa de `CHANGELOG.md` (incluyendo historial `0.7.0`–`0.9.0`) y de las categorías de `.github/release.yml` (`Agregado`, `Cambiado`, `Corregido`, `Documentación`, `Mantenimiento`, `Otros cambios`).
- **Selector visual de Zonas inteligentes simplificado en el Dashboard:** 3 bloques atómicos sin descripciones redundantes en *Exclusiones, ubicación y umbral* separados de *Ubicaciones manuales adicionales*, con `CardFooter` contextual de guardado (*Guardar y recalcular ofertas*) y alertas ámbar diferenciadas en `IngestProgressDrawer` y `ScrapersPanel`.

### Corregido
- **Blindaje anti-duplicación en 3 capas para ubicaciones:** deduplicación *accent-insensitive* y *case-insensitive* (NFKD) en `html_common.py` y `ChipListEditor`, más intercepción inteligente (`onInterceptAdd`) en *Ubicaciones manuales adicionales* para bloquear duplicados o modalidades de trabajo y activar zonas apagadas con avisos inline accesibles en español.
- **Rate-limit silencioso en LinkedIn Guest:** si `linkedin_guest` devuelve `0` ofertas por bloqueos `HTTP 429`, `scraper_runs` ahora registra `status = error` y el motivo en `error_message` en lugar de reportar `success`.

### Notas de migración
- **Cero migraciones SQLite destructivas:** `0.10.0` es 100% retrocompatible con `data/`, `.env`, `contact.yaml` y archivos `tracks/*.yaml` existentes.
- Los perfiles con ubicaciones legacy (`"buenos-aires-amba"`, `"Buenos Aires"`, `"AMBA"`, `"CABA"`, `"GBA"`, `"Remoto"`) se canonicalizan automáticamente a las 3 zonas atómicas sin perder filtros.
- `AEOK` (`aeok_ingestor.py`) permanece sin cambios en esta versión.
- Comando recomendado de actualización: `./scripts/update.sh --check` seguido de `./scripts/update.sh` (o desde el botón **Buscar actualizaciones** en el Dashboard).

## [0.9.0] - 2026-12-31

### Agregado
- **Flujo unificado en *Explorar ofertas* y filtrado por estado:** soporte de consulta `exclude_applied` e indicador calculado `is_new` en `/api/users/{user_id}/jobs` y `/api/jobs` (cero migraciones SQLite), ocultando por defecto ofertas postuladas o cerradas en *Explorar ofertas* y destacando las de la última búsqueda.
- **Colores de perfil y matriz editable de alcance de *Mi Carrera*:** campos opcionales `TrackProfile.color` (8 tokens semánticos accesibles con fallback determinista) y `CvSettings.excluded_evidence_ids` aplicados de punta a punta en `filter_facts_for_track` y `qa_cv_gate` (`EXCLUDED_EVIDENCE`). Se sumaron selector interactivo de color, opción *"Usar toda Mi Carrera"* frente a etiquetas reales, toggles por ítem para incluir/excluir evidencias y píldoras de color de perfil en `CareerBankEditor` y `TopBar`.
- **Panel lateral operativo (`Sheet`) en Kanban:** al hacer clic en cualquier tarjeta del tablero Kanban se abre un panel lateral dedicado para editar notas personales, cambiar de etapa, inspeccionar/descargar PDFs ES/EN (con alertas ámbar persistentes de QA) y volver directo a *Explorar ofertas*.
- **Motor de actualización segura (`app/shared/update_verify.py` + `scripts/update.sh`):** clasificación SemVer automática (`PATCH` / `MINOR` / `MAJOR`), modo `--check` con notas desde `CHANGELOG.md`, protección `MAJOR` que exige `--allow-major`, backups SQLite WAL en línea mediante `scripts/backup-db.sh`, snapshots SHA-256 + permisos `0600` de archivos privados, verificación post-actualización de Pydantic + integridad SQLite y rollback automático ante fallos.
- **Entorno de staging aislado (`scripts/run-staging.sh`):** levanta la aplicación en `http://127.0.0.1:8001` con `.staging-data/` aislado del directorio `data/` de producción, incluyendo clonado seguro `--copy-data` compatible con WAL.
- **Versionado y GitHub Releases automatizados:** exposición de `version` desde `pyproject.toml` en `GET /health` y metadatos de FastAPI, incorporación de `.github/workflows/release.yml` y `.github/release.yml`, y validaciones de sintaxis shell + consistencia SemVer/changelog en `scripts/check.sh`.

### Cambiado
- **Puntaje de afinidad unificado en la UI:** se reemplazó la doble métrica *"Léx"* + IA en las tarjetas de ofertas por un único puntaje claro (`BotIcon` + nota/puntaje cuando tiene evaluación IA, o puntaje base limpio en caso contrario), manteniendo `lexical_score` y `score_numeric` separados en SQLite.
- **Jerarquía más limpia en `OfferDossier`:** se retiró el bloque sobredimensionado de Kanban/notas de *Explorar ofertas*, se movió la descripción de la oferta justo debajo del desglose de afinidad, se agregó una barra de acciones compacta (toggle `BookmarkIcon` para *Guardada*, *Me postulé* y menú `⋯` para acciones secundarias) y se simplificó *"Solo aptas / Todas"* a un interruptor discreto *Incluir descartadas por filtros*.
- **Glosario consistente de iconos Lucide:** estandarización de iconos de estado en *Explorar*, *Dossier* y *Kanban* sin colisión semántica con los iconos de IA (`BotIcon` / `SparklesIcon`).

### Corregido
- **Estado por defecto en `OfferDossier`:** las ofertas recién ingresadas sin fila en `applications` ahora se muestran como *Nueva* (marcador sin relleno) en lugar de figurar erróneamente como *Preseleccionada*.
- **Hidratación determinista de URLs en PDFs ES/EN:** `rendercv_runner.py` ahora hidrata `certifications[*].url` y `projects[*].url` faltantes desde `master_facts.yaml` por `evidence_id` antes de compilar con RenderCV, preservando los enlaces clicables aunque un LLM los omita al traducir.
- **Ajustes visuales en móvil:** corrección de desbordamiento horizontal en `TabsList` y saltos de línea en contadores en pantallas angostas (`390×844`).

### Notas de migración
- **Cero migraciones SQLite destructivas:** `0.9.0` es 100% retrocompatible con directorios `data/`, `.env`, `contact.yaml` y bases SQLite existentes de `0.8.x`.
- Los archivos YAML de perfiles existentes sin `color` ni `cv_settings.excluded_evidence_ids` siguen cargando sin cambios y reciben un color determinista estable en la interfaz.
- Comando recomendado de actualización: `./scripts/update.sh --check` seguido de `./scripts/update.sh`.

## [0.8.1] - 2026-12-30

### Agregado
- Skill de tailoring de CV orientado a ATS (priorización `P1/P2/P3`, 2–3 proyectos, orden de recorte) y advertencias no bloqueantes en español en `qa_cv_gate` (`strict_qa=False`, bloqueando solo PII o borradores vacíos).
- Advertencias persistentes de QA de CV por variante (`es`/`en`) (`005_cv_qa_warnings.sql`) visibles en *Explorar* y *Kanban*.

### Corregido
- Refresco silencioso en la UI sin saltos de scroll ni pérdida de la oferta seleccionada, visibilidad/autoselección inmediata de ofertas cargadas manualmente y formato internacional de teléfono en RenderCV.

## [0.8.0] - 2026-12-29

### Agregado
- Dashboard autosuficiente con generación bilingüe de CVs (`ES`/`EN`/`Ambos`), `contact.yaml` local (`0600`) con redes sociales, `cert.url`, `TrackProfile.purpose`, vista previa PDF a costo $0, búsqueda multi-perfil en vivo vía SSE, favicon SVG propio y compactación legible de 1 página en `engineeringresumes` (`>= 9.5pt`).

## [0.7.0] - 2026-12-28

### Agregado
- Arquitectura multi-usuario 100% YAML (`data/users/<user_id>/`), `003_users.sql`, limpieza basada en `published_at` protegiendo el historial de Kanban, `permanent_rejects`, ingesta SSE en vivo, selector de usuario *"¿Quién sos?"* y editor visual de *Mi Carrera*.
