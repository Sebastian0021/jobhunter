-- Fase 8: multi-language CV PDF variants per application (e.g. {"es": "...", "en": "..."})
ALTER TABLE applications ADD COLUMN cv_variants_json TEXT NOT NULL DEFAULT '{}';
