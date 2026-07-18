-- PR-0 initial schema (spec §5.1). Only the tables PR-0 uses.
-- UTC timestamps; JSON columns hold canonical, stable JSON.
-- Future entities (§5.2) are documented in docs/adr/, not created here.

CREATE TABLE users (
    id           TEXT PRIMARY KEY,            -- uuid4 hex
    display_name TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE projects (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL REFERENCES users(id),
    name        TEXT NOT NULL,
    description TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE collections (
    id                             TEXT PRIMARY KEY,
    project_id                     TEXT NOT NULL REFERENCES projects(id),
    name                           TEXT NOT NULL,
    owner_user_id                  TEXT NOT NULL REFERENCES users(id),
    visibility                     TEXT NOT NULL DEFAULT 'private',  -- private|project|public
    allowed_models_json            TEXT,        -- null = no restriction
    allowed_retention_classes_json TEXT,        -- null = no restriction
    created_at                     TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at                     TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(project_id, name)
);

CREATE TABLE source_documents (
    id            TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL REFERENCES collections(id),
    external_id   TEXT NOT NULL,               -- paper_id = sha256(file_bytes)[:16]
    title         TEXT NOT NULL,
    source_type   TEXT NOT NULL DEFAULT 'pdf',
    content_hash  TEXT NOT NULL,               -- full sha256 of file bytes
    metadata_json TEXT NOT NULL DEFAULT '{}',  -- authors, source_path, num_chunks, ...
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(collection_id, external_id)
);

CREATE TABLE jobs (
    id                 TEXT PRIMARY KEY,
    project_id         TEXT NOT NULL REFERENCES projects(id),
    task_name          TEXT NOT NULL,
    status             TEXT NOT NULL DEFAULT 'running',  -- running|succeeded|failed|paused
    idempotency_key    TEXT NOT NULL,
    requested_model_id TEXT,
    effective_model_id TEXT,
    prompt_version     TEXT NOT NULL,
    config_hash        TEXT NOT NULL,
    input_content_hash TEXT NOT NULL,
    fallback_used      INTEGER NOT NULL DEFAULT 0,
    started_at         TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at        TEXT,
    error_code         TEXT,
    error_message      TEXT,
    metadata_json      TEXT NOT NULL DEFAULT '{}',
    UNIQUE(task_name, idempotency_key)
);

CREATE TABLE provider_calls (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id                TEXT NOT NULL REFERENCES jobs(id),
    provider_name         TEXT NOT NULL,
    protocol              TEXT NOT NULL,      -- anthropic-messages | openai-compatible
    requested_model_id    TEXT NOT NULL,
    effective_model_id    TEXT,
    provider_request_id   TEXT,
    status                TEXT NOT NULL,      -- ok | error
    input_tokens          INTEGER,            -- null = provider did not report
    output_tokens         INTEGER,
    estimated_cost_usd    REAL,               -- null = unknown (no pricing snapshot)
    pricing_snapshot_json TEXT,
    latency_ms            INTEGER NOT NULL DEFAULT 0,
    fallback_used         INTEGER NOT NULL DEFAULT 0,
    error_type            TEXT,               -- normalized category (spec §8.2)
    error_message         TEXT,
    request_metadata_json  TEXT NOT NULL DEFAULT '{}',  -- hashes/metadata, not content
    response_metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at            TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE evaluation_examples (
    id              TEXT NOT NULL,
    dataset_name    TEXT NOT NULL,
    dataset_version TEXT NOT NULL,
    split           TEXT NOT NULL,
    example_type    TEXT NOT NULL,            -- analogy | hint_problem
    payload_json    TEXT NOT NULL,
    content_hash    TEXT NOT NULL,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (dataset_name, dataset_version, id)
);

CREATE TABLE evaluation_runs (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_name          TEXT NOT NULL,
    dataset_version       TEXT NOT NULL,
    task_name             TEXT NOT NULL,      -- retrieval-baseline | model-output
    status                TEXT NOT NULL DEFAULT 'running',  -- running|ok|failed|invalid
    config_hash           TEXT NOT NULL,
    prompt_version        TEXT NOT NULL,
    requested_models_json TEXT NOT NULL DEFAULT '[]',
    fallback_disabled     INTEGER NOT NULL DEFAULT 1,
    started_at            TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at           TEXT,
    summary_metrics_json  TEXT,
    notes                 TEXT
);

CREATE TABLE retrieval_results (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    evaluation_run_id     INTEGER NOT NULL REFERENCES evaluation_runs(id),
    evaluation_example_id TEXT NOT NULL,
    rank                  INTEGER,
    candidate_id          TEXT,               -- chunk_id / anonymized model key
    candidate_source_id   TEXT,               -- paper_id
    score                 REAL,
    signal                TEXT NOT NULL,      -- baseline_v0 | model_output | error
    metadata_json         TEXT NOT NULL DEFAULT '{}',
    created_at            TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(evaluation_run_id, evaluation_example_id, signal, candidate_id)
);
