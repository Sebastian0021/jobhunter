-- Initial job-hunter SQLite schema (100% profile/domain-agnostic).

CREATE TABLE IF NOT EXISTS tracks (
    track_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    config_hash TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL,
    external_id TEXT NOT NULL,
    dedup_hash TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    url TEXT NOT NULL,
    location TEXT,
    work_mode TEXT,
    salary_min REAL,
    salary_max REAL,
    currency TEXT,
    description_raw TEXT NOT NULL,
    published_at TEXT,
    ingested_at TEXT NOT NULL,
    raw_payload_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (source_id, external_id)
);

CREATE TABLE IF NOT EXISTS job_matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    track_id TEXT NOT NULL REFERENCES tracks(track_id) ON DELETE CASCADE,
    prefilter_passed INTEGER NOT NULL DEFAULT 0,
    score_grade TEXT,
    score_numeric REAL,
    ats_keywords_matched_json TEXT NOT NULL DEFAULT '[]',
    ats_keywords_missing_json TEXT NOT NULL DEFAULT '[]',
    rationale TEXT,
    scored_at TEXT,
    UNIQUE (job_id, track_id)
);

CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    track_id TEXT NOT NULL REFERENCES tracks(track_id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    cv_pdf_path TEXT,
    form_answers_json TEXT,
    notes TEXT,
    applied_at TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE (job_id, track_id)
);

CREATE TABLE IF NOT EXISTS scraper_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ingestor_id TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    items_fetched INTEGER NOT NULL DEFAULT 0,
    items_new INTEGER NOT NULL DEFAULT 0,
    error_message TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_ingested_at ON jobs(ingested_at DESC);
CREATE INDEX IF NOT EXISTS idx_job_matches_track_score
    ON job_matches(track_id, prefilter_passed, score_numeric DESC);
CREATE INDEX IF NOT EXISTS idx_applications_track_status
    ON applications(track_id, status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_scraper_runs_ingestor_started
    ON scraper_runs(ingestor_id, started_at DESC);
