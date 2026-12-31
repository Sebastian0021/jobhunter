-- Fase 8.1: persist per-variant QA warnings alongside generated CV PDFs (e.g. {"es": [...], "en": [...]})
ALTER TABLE applications ADD COLUMN cv_qa_warnings_json TEXT NOT NULL DEFAULT '{}';
