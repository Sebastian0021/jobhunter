-- Fase 9.2: persistent per-offer chat threads and compiled CV version history.

CREATE TABLE IF NOT EXISTS offer_chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    job_id INTEGER NOT NULL,
    track_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_offer_chat_messages_scope
    ON offer_chat_messages(user_id, job_id, track_id, id);

CREATE TABLE IF NOT EXISTS offer_cv_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    job_id INTEGER NOT NULL,
    track_id TEXT NOT NULL,
    language TEXT NOT NULL CHECK (language IN ('es', 'en')),
    pdf_path TEXT NOT NULL,
    draft_json TEXT NOT NULL,
    qa_warnings_json TEXT NOT NULL DEFAULT '[]',
    is_primary INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0, 1)),
    created_at TEXT NOT NULL,
    FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_offer_cv_history_scope
    ON offer_cv_history(user_id, job_id, track_id, language, is_primary, id);
