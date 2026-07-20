-- PR-4 statement formalization sessions and compiler runs (ADR-030..035).
-- status is restricted to the non-PROOF_* subset of domain.verification.VerificationStatus:
-- STATEMENT_ELABORATED != PROOF_VERIFIED (spec §4.1); no row can ever record a PROOF_* status.

CREATE TABLE formalization_sessions (
    id                       TEXT PRIMARY KEY,
    project_id               TEXT NOT NULL REFERENCES projects(id),
    statement_text           TEXT NOT NULL,
    collection               TEXT,
    status                   TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN (
        'DRAFT',
        'INTERPRETATION_PROPOSED',
        'INTERPRETATION_CONFIRMED',
        'STATEMENT_GENERATED',
        'STATEMENT_ELABORATED',
        'FAILED'
    )),
    interpretation_json      TEXT,        -- NormalizedInterpretation, once proposed
    generated_statement_json TEXT,        -- GeneratedStatement, once generated (F2)
    toolchain_id             TEXT,        -- set once elaboration is attempted (F3+)
    error_code               TEXT,
    error_message            TEXT,
    created_at               TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at               TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX idx_formalization_sessions_project_status
    ON formalization_sessions (project_id, status, created_at);

CREATE TABLE compiler_runs (
    id                         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id                 TEXT NOT NULL REFERENCES formalization_sessions(id),
    job_id                     TEXT NOT NULL REFERENCES jobs(id),
    toolchain_id               TEXT NOT NULL,
    submitted_source_hash      TEXT NOT NULL,
    compiled_source_hash       TEXT,
    exit_code                  INTEGER,
    timed_out                  INTEGER NOT NULL DEFAULT 0 CHECK (timed_out IN (0, 1)),
    target_declaration_exists  INTEGER,
    unsolved_goals             INTEGER,
    transitive_axioms_json     TEXT NOT NULL DEFAULT '[]',
    stdout                     TEXT,
    stderr                     TEXT,
    duration_ms                INTEGER,
    created_at                 TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX idx_compiler_runs_session ON compiler_runs (session_id, created_at);
CREATE INDEX idx_compiler_runs_job ON compiler_runs (job_id);
