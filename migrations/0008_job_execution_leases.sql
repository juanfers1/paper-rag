-- S09A / ADR-045: project/action-scoped jobs, fenced leases, and local replay artifacts.
-- Migrations 0001-0007 remain byte-identical. Rebuild jobs only to remove the original
-- global UNIQUE(task_name, idempotency_key), which cannot express project/action scope.

PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

CREATE TABLE jobs_s09a (
    id                       TEXT PRIMARY KEY,
    project_id               TEXT NOT NULL REFERENCES projects(id),
    task_name                TEXT NOT NULL,
    status                   TEXT NOT NULL DEFAULT 'running',
    idempotency_key          TEXT NOT NULL,
    requested_model_id       TEXT,
    effective_model_id       TEXT,
    prompt_version           TEXT NOT NULL,
    config_hash              TEXT NOT NULL,
    input_content_hash       TEXT NOT NULL,
    fallback_used            INTEGER NOT NULL DEFAULT 0,
    started_at               TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at              TEXT,
    error_code               TEXT CHECK (error_code IS NULL OR length(error_code) <= 128),
    error_message            TEXT,
    metadata_json            TEXT NOT NULL DEFAULT '{}',

    session_scope            TEXT NOT NULL DEFAULT 'legacy'
        CHECK (session_scope IN (
            'legacy', 'project', 'socratic', 'formalization', 'evaluation',
            'conversation', 'ingestion', 'system'
        )),
    session_id               TEXT NOT NULL DEFAULT '',
    action_scope             TEXT NOT NULL DEFAULT 'legacy'
        CHECK (action_scope IN ('legacy', 'request', 'turn', 'step', 'run', 'batch', 'retry')),
    action_id                TEXT NOT NULL DEFAULT '',
    canonical_input_hash     TEXT NOT NULL DEFAULT '',
    model_hash               TEXT,
    source_hash              TEXT,
    retention_owner_kind     TEXT NOT NULL DEFAULT 'legacy-job'
        CHECK (retention_owner_kind IN (
            'legacy-job', 'action', 'socratic-session', 'formalization-session',
            'evaluation-run', 'conversation', 'ingestion'
        )),
    retention_owner_id       TEXT NOT NULL DEFAULT '',
    execution_state          TEXT NOT NULL DEFAULT 'indeterminate'
        CHECK (execution_state IN (
            'pending', 'leased', 'in_flight', 'indeterminate', 'succeeded',
            'rejected', 'result_purged'
        )),
    attempt_number           INTEGER NOT NULL DEFAULT 0 CHECK (attempt_number >= 0),
    fencing_token            INTEGER NOT NULL DEFAULT 0 CHECK (fencing_token >= 0),
    lease_owner              TEXT,
    lease_expires_at         REAL,
    execution_updated_at     REAL,

    UNIQUE(project_id, task_name, action_scope, action_id, idempotency_key),
    CHECK (length(task_name) BETWEEN 1 AND 128),
    CHECK (length(idempotency_key) BETWEEN 1 AND 512),
    CHECK (length(session_id) <= 512),
    CHECK (length(action_id) <= 512),
    CHECK (length(retention_owner_id) <= 512),
    CHECK (lease_owner IS NULL OR length(lease_owner) BETWEEN 1 AND 256),
    CHECK (
        (execution_state IN ('leased', 'in_flight')
            AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)
        OR
        (execution_state NOT IN ('leased', 'in_flight'))
    )
);

INSERT INTO jobs_s09a (
    id, project_id, task_name, status, idempotency_key, requested_model_id,
    effective_model_id, prompt_version, config_hash, input_content_hash,
    fallback_used, started_at, finished_at, error_code, error_message, metadata_json,
    session_scope, session_id, action_scope, action_id, canonical_input_hash,
    model_hash, source_hash, retention_owner_kind, retention_owner_id,
    execution_state, attempt_number, fencing_token, execution_updated_at
)
SELECT
    id, project_id, task_name, status, idempotency_key, requested_model_id,
    effective_model_id, prompt_version, config_hash, input_content_hash,
    fallback_used, started_at, finished_at, error_code, error_message, metadata_json,
    'legacy', project_id, 'legacy', '', input_content_hash,
    NULL, NULL, 'legacy-job', id,
    'indeterminate', 0, 0, CAST(strftime('%s', 'now') AS REAL)
FROM jobs;

DROP TABLE jobs;
ALTER TABLE jobs_s09a RENAME TO jobs;

CREATE INDEX jobs_execution_state_idx
    ON jobs(execution_state, lease_expires_at, project_id);
CREATE INDEX jobs_session_scope_idx
    ON jobs(project_id, session_scope, session_id, started_at, id);
CREATE INDEX jobs_action_scope_idx
    ON jobs(project_id, action_scope, action_id, started_at, id);

CREATE TABLE job_execution_attempts (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id                   TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    attempt_number           INTEGER NOT NULL CHECK (attempt_number > 0),
    fencing_token            INTEGER NOT NULL CHECK (fencing_token > 0),
    lease_owner              TEXT NOT NULL CHECK (length(lease_owner) BETWEEN 1 AND 256),
    state                    TEXT NOT NULL
        CHECK (state IN ('leased', 'in_flight', 'fenced', 'indeterminate', 'succeeded', 'rejected')),
    claimed_at               REAL NOT NULL,
    lease_expires_at         REAL NOT NULL,
    updated_at               REAL NOT NULL,
    finished_at              REAL,
    error_code               TEXT,
    UNIQUE(job_id, attempt_number),
    UNIQUE(job_id, fencing_token),
    UNIQUE(job_id, attempt_number, fencing_token)
);

CREATE INDEX job_execution_attempts_state_idx
    ON job_execution_attempts(state, lease_expires_at, job_id);

CREATE TABLE generation_results (
    id                       TEXT PRIMARY KEY,
    job_id                   TEXT NOT NULL UNIQUE REFERENCES jobs(id) ON DELETE CASCADE,
    attempt_number           INTEGER NOT NULL CHECK (attempt_number > 0),
    fencing_token            INTEGER NOT NULL CHECK (fencing_token > 0),
    canonical_input_hash     TEXT NOT NULL,
    config_hash              TEXT NOT NULL,
    model_hash               TEXT NOT NULL,
    source_hash              TEXT NOT NULL,
    retention_owner_kind     TEXT NOT NULL,
    retention_owner_id       TEXT NOT NULL,
    result_content           TEXT,
    result_content_hash      TEXT,
    metadata_json            TEXT NOT NULL DEFAULT '{}',
    created_at               REAL NOT NULL,
    tombstoned_at            REAL,
    UNIQUE(job_id, attempt_number, fencing_token),
    CHECK (length(CAST(result_content AS BLOB)) <= 1048576),
    CHECK (length(CAST(metadata_json AS BLOB)) <= 65536 AND json_valid(metadata_json)),
    CHECK (length(canonical_input_hash) = 64 AND canonical_input_hash NOT GLOB '*[^0-9a-f]*'),
    CHECK (length(config_hash) = 64 AND config_hash NOT GLOB '*[^0-9a-f]*'),
    CHECK (length(model_hash) = 64 AND model_hash NOT GLOB '*[^0-9a-f]*'),
    CHECK (length(source_hash) = 64 AND source_hash NOT GLOB '*[^0-9a-f]*'),
    CHECK (result_content_hash IS NULL OR
        (length(result_content_hash) = 64 AND result_content_hash NOT GLOB '*[^0-9a-f]*')),
    CHECK (length(retention_owner_id) BETWEEN 1 AND 512),
    FOREIGN KEY (job_id, attempt_number, fencing_token)
        REFERENCES job_execution_attempts(job_id, attempt_number, fencing_token),
    CHECK (
        (tombstoned_at IS NULL AND result_content IS NOT NULL
            AND result_content_hash IS NOT NULL AND length(result_content_hash) = 64)
        OR
        (tombstoned_at IS NOT NULL AND result_content IS NULL
            AND result_content_hash IS NULL AND metadata_json = '{}')
    )
);

CREATE INDEX generation_results_owner_idx
    ON generation_results(retention_owner_kind, retention_owner_id, tombstoned_at);

CREATE TRIGGER generation_results_bind_active_attempt
BEFORE INSERT ON generation_results
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1
        FROM jobs AS j
        JOIN job_execution_attempts AS a
          ON a.job_id = j.id
         AND a.attempt_number = NEW.attempt_number
         AND a.fencing_token = NEW.fencing_token
        WHERE j.id = NEW.job_id
          AND j.execution_state = 'in_flight'
          AND a.state = 'in_flight'
          AND j.canonical_input_hash = NEW.canonical_input_hash
          AND j.config_hash = NEW.config_hash
          AND j.model_hash = NEW.model_hash
          AND j.source_hash = NEW.source_hash
          AND j.retention_owner_kind = NEW.retention_owner_kind
          AND j.retention_owner_id = NEW.retention_owner_id
    ) THEN RAISE(ABORT, 'generation result is not bound to the active fenced attempt') END;
END;

COMMIT;
PRAGMA foreign_keys = ON;
