# Changelog

All notable changes to **job-hunter** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html)
using clean tags (`vMAJOR.MINOR.PATCH`).

## [Unreleased]

## [0.9.0] - 2026-12-31

### Added
- **Unified Explorer workflow & status filtering:** added `exclude_applied` query support and computed `is_new` indicators in `/api/users/{user_id}/jobs` and `/api/jobs` (zero SQLite migrations), hiding applied/closed offers by default in *Explorar ofertas* while highlighting offers from the latest ingestion run.
- **Profile colors & editable *Mi Carrera* scope matrix:** added optional `TrackProfile.color` (8 accessible semantic tokens with deterministic fallback) and `CvSettings.excluded_evidence_ids` enforced end-to-end in `filter_facts_for_track` and `qa_cv_gate` (`EXCLUDED_EVIDENCE`). Added interactive color picker, *"Usar toda Mi Carrera"* vs real tag chips, per-item include/exclude toggles, and color profile pills in `CareerBankEditor` and `TopBar`.
- **Operational Kanban `Sheet`:** clicking any Kanban card now opens a dedicated side `Sheet` to edit personal notes, change stages, inspect/download ES/EN PDFs (with persistent amber QA alerts), and jump back to *Explorar ofertas*.
- **Safe update engine (`app/shared/update_verify.py` + `scripts/update.sh`):** automatic SemVer classification (`PATCH` / `MINOR` / `MAJOR`), `--check` dry-run with `CHANGELOG.md` notes, `MAJOR` guard requiring `--allow-major`, online WAL SQLite backups via `scripts/backup-db.sh`, SHA-256 + `0600` permission snapshots of private files, post-update Pydantic + SQLite integrity verification, and automatic rollback on failure.
- **Isolated staging environment (`scripts/run-staging.sh`):** runs the app on `http://127.0.0.1:8001` with `.staging-data/` isolated from production `data/`, including optional `--copy-data` WAL-safe snapshot cloning.
- **Versioning & automated GitHub Releases:** exposed `version` from `pyproject.toml` on `GET /health` and FastAPI metadata, added `.github/workflows/release.yml` and `.github/release.yml`, and added shell syntax + SemVer/changelog guardrails to `scripts/check.sh`.

### Changed
- **Unified affinity score in UI:** replaced dual *"Léx"* + AI scores on offer cards with a single clear score (`BotIcon` + grade/score when AI-evaluated, or clean base score otherwise), keeping `lexical_score` and `score_numeric` separated in SQLite.
- **Cleaner `OfferDossier` hierarchy:** removed the oversized Kanban/notes block from *Explorar ofertas*, moved job description right below affinity breakdown, added compact action bar (`BookmarkIcon` toggle for *Guardada*, *Me postulé*, and `⋯` menu for secondary actions), and demoted *"Solo aptas / Todas"* to a subtle *Incluir descartadas por filtros* switch.
- **Consistent Lucide icon glossary:** standardized status icons across Explorer, Dossier, and Kanban with zero semantic collision with AI icons (`BotIcon` / `SparklesIcon`).

### Fixed
- **Default status in `OfferDossier`:** newly ingested offers without an `applications` row now display as *Nueva* (unfilled bookmark) instead of falsely appearing as *Preseleccionada*.
- **Deterministic URL hydration in ES/EN PDFs:** `rendercv_runner.py` now hydrates missing `certifications[*].url` and `projects[*].url` from `master_facts.yaml` by `evidence_id` before RenderCV compilation so clickable links are preserved even if an LLM omits them when translating.
- **Mobile layout polish:** fixed horizontal overflow in `TabsList` and counter wrapping on narrow viewports (`390×844`).

### Migration Notes
- **Zero destructive SQLite migrations:** `0.9.0` is 100% backwards-compatible with existing `data/`, `.env`, `contact.yaml`, and SQLite databases from `0.8.x`.
- Existing track YAML files without `color` or `cv_settings.excluded_evidence_ids` continue to load without changes and receive a stable deterministic color in the UI.
- Recommended upgrade command: `./scripts/update.sh --check` followed by `./scripts/update.sh`.

## [0.8.1] - 2026-12-30

### Added
- ATS-focused CV tailoring skill (`P1/P2/P3` prioritization, 2–3 projects, trim order) and non-blocking Spanish `qa_cv_gate` warnings (`strict_qa=False`, hard-blocking only PII/empty drafts).
- Persistent per-variant (`es`/`en`) CV QA warnings (`005_cv_qa_warnings.sql`) surfaced in Explorer and Kanban.

### Fixed
- Silent UI refresh without scroll jumps or losing the selected offer, immediate visibility/auto-selection of manual offers, and international phone formatting in RenderCV.

## [0.8.0] - 2026-12-29

### Added
- Self-sufficient Dashboard with bilingual CV generation (`ES`/`EN`/`Ambos`), local `contact.yaml` (`0600`) with social networks, `cert.url`, `TrackProfile.purpose`, \$0 PDF preview, multi-profile live SSE search, custom SVG favicon, and readable 1-page `engineeringresumes` PDF compaction (`>= 9.5pt`).

## [0.7.0] - 2026-12-28

### Added
- Multi-user YAML-only architecture (`data/users/<user_id>/`), `003_users.sql`, `published_at`-based cleanup protecting Kanban history, `permanent_rejects`, live SSE ingestion, *"¿Quién sos?"* user selector, and *Mi Carrera* visual editor.
