-- Multi-user schema migration (0..N users sharing jobs, isolating tracks/matches/apps/rejects).
-- Note: apply_migrations temporarily disables PRAGMA foreign_keys outside the transaction
-- and verifies PRAGMA foreign_key_check before committing.

CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    cv_enabled INTEGER NOT NULL DEFAULT 1,
    default_max_active_days INTEGER NOT NULL DEFAULT 14,
    updated_at TEXT NOT NULL
);

INSERT OR IGNORE INTO users (
    user_id, display_name, cv_enabled, default_max_active_days, updated_at
)
VALUES ('default', 'Default', 1, 14, '1970-01-01T00:00:00Z');

CREATE TABLE tracks_new (
    user_id TEXT NOT NULL DEFAULT 'default' REFERENCES users(user_id) ON DELETE CASCADE,
    track_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    is_default INTEGER NOT NULL DEFAULT 0,
    config_hash TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, track_id)
);

INSERT INTO tracks_new (
    user_id, track_id, display_name, enabled, is_default, config_hash, updated_at
)
SELECT 'default', track_id, display_name, enabled, 0, config_hash, updated_at
FROM tracks;

DROP TABLE tracks;
ALTER TABLE tracks_new RENAME TO tracks;

CREATE TABLE job_matches_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL DEFAULT 'default',
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    track_id TEXT NOT NULL,
    prefilter_passed INTEGER NOT NULL DEFAULT 0,
    lexical_score REAL,
    lexical_breakdown_json TEXT NOT NULL DEFAULT '{}',
    score_grade TEXT,
    score_numeric REAL,
    ats_keywords_matched_json TEXT NOT NULL DEFAULT '[]',
    ats_keywords_missing_json TEXT NOT NULL DEFAULT '[]',
    rationale TEXT,
    scored_at TEXT,
    FOREIGN KEY (user_id, track_id) REFERENCES tracks(user_id, track_id) ON DELETE CASCADE,
    UNIQUE (user_id, job_id, track_id)
);

INSERT INTO job_matches_new (
    id, user_id, job_id, track_id, prefilter_passed, lexical_score,
    lexical_breakdown_json, score_grade, score_numeric,
    ats_keywords_matched_json, ats_keywords_missing_json, rationale, scored_at
)
SELECT
    id, 'default', job_id, track_id, prefilter_passed, lexical_score,
    lexical_breakdown_json, score_grade, score_numeric,
    ats_keywords_matched_json, ats_keywords_missing_json, rationale, scored_at
FROM job_matches;

DROP TABLE job_matches;
ALTER TABLE job_matches_new RENAME TO job_matches;

CREATE TABLE applications_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL DEFAULT 'default',
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    track_id TEXT NOT NULL,
    status TEXT NOT NULL,
    cv_pdf_path TEXT,
    form_answers_json TEXT,
    notes TEXT,
    applied_at TEXT,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id, track_id) REFERENCES tracks(user_id, track_id) ON DELETE CASCADE,
    UNIQUE (user_id, job_id, track_id)
);

INSERT INTO applications_new (
    id, user_id, job_id, track_id, status, cv_pdf_path,
    form_answers_json, notes, applied_at, updated_at
)
SELECT
    id, 'default', job_id, track_id, status, cv_pdf_path,
    form_answers_json, notes, applied_at, updated_at
FROM applications;

DROP TABLE applications;
ALTER TABLE applications_new RENAME TO applications;

CREATE TABLE IF NOT EXISTS permanent_rejects (
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    dedup_hash TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '',
    external_id TEXT NOT NULL DEFAULT '',
    rejected_at TEXT NOT NULL,
    PRIMARY KEY (user_id, dedup_hash)
);

ALTER TABLE scraper_runs ADD COLUMN user_id TEXT;

CREATE INDEX IF NOT EXISTS idx_tracks_user_default
    ON tracks(user_id, is_default DESC, track_id);
CREATE INDEX IF NOT EXISTS idx_job_matches_track_score
    ON job_matches(user_id, track_id, prefilter_passed, score_numeric DESC);
CREATE INDEX IF NOT EXISTS idx_job_matches_track_ranking
    ON job_matches(user_id, track_id, prefilter_passed, score_numeric DESC, lexical_score DESC);
CREATE INDEX IF NOT EXISTS idx_applications_track_status
    ON applications(user_id, track_id, status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_permanent_rejects_user_source
    ON permanent_rejects(user_id, source_id, external_id);
CREATE INDEX IF NOT EXISTS idx_scraper_runs_user_ingestor_started
    ON scraper_runs(user_id, ingestor_id, started_at DESC);
