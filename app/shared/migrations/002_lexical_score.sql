-- Add independent lexical score and breakdown columns without touching LLM evaluation columns.

ALTER TABLE job_matches ADD COLUMN lexical_score REAL;
ALTER TABLE job_matches ADD COLUMN lexical_breakdown_json TEXT NOT NULL DEFAULT '{}';

CREATE INDEX IF NOT EXISTS idx_job_matches_track_ranking
    ON job_matches(track_id, prefilter_passed, score_numeric DESC, lexical_score DESC);
