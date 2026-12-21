
PRAGMA foreign_keys = ON;

BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS source_record (
    record_id TEXT PRIMARY KEY,
    snapshot_id INTEGER REFERENCES snapshot(id),
    query TEXT NOT NULL,
    source_url TEXT NOT NULL,
    parsed_at TEXT NOT NULL,
    status TEXT NOT NULL,
    raw_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_attempt (
    id INTEGER PRIMARY KEY,
    cache_key TEXT NOT NULL,
    stage TEXT NOT NULL,
    record_id TEXT REFERENCES source_record(record_id),
    pair_id TEXT,
    source_rank INTEGER,
    profile_url TEXT,
    annotator_id TEXT NOT NULL,
    rubric_version TEXT NOT NULL,
    model_version TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    settings_json TEXT NOT NULL,
    attempt_no INTEGER NOT NULL,
    input_json TEXT NOT NULL,
    raw_output TEXT,
    validation_status TEXT NOT NULL,
    validation_error TEXT,
    result_json TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS valid_llm_result
    ON llm_attempt(cache_key)
    WHERE validation_status = 'valid';

CREATE INDEX IF NOT EXISTS llm_attempt_key
    ON llm_attempt(cache_key, attempt_no);

CREATE VIEW IF NOT EXISTS qwen_scores AS
SELECT
    a.pair_id,
    r.query,
    r.source_url,
    r.parsed_at,
    a.source_rank,
    a.profile_url,
    a.annotator_id,
    a.rubric_version,
    a.model_version,
    a.prompt_version,
    a.created_at,
    json_extract(a.result_json, '$.operation_score')
        AS operation_score,
    json_extract(a.result_json, '$.operation_reason')
        AS operation_reason,
    json_extract(a.result_json, '$.operation_evidence')
        AS operation_evidence,
    json_extract(a.result_json, '$.constraints')
        AS constraints_json,
    json_extract(a.result_json, '$.full_match')
        AS full_match,
    a.raw_output,
    a.validation_status,
    a.input_json,
    a.result_json
FROM llm_attempt AS a
JOIN source_record AS r
    ON r.record_id = a.record_id
WHERE a.stage = 'score'
  AND a.validation_status = 'valid';

COMMIT;
