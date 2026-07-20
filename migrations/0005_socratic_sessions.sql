-- PR-3 Socratic tutoring sessions and per-level turns (ADR-024).

CREATE TABLE socratic_sessions (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(id),
    statement     TEXT NOT NULL,
    user_progress TEXT NOT NULL,
    collection    TEXT,
    status        TEXT NOT NULL DEFAULT 'active' CHECK (
        status IN ('active', 'unblocked', 'paused', 'closed')
    ),
    unlock_level  INTEGER CHECK (unlock_level BETWEEN 1 AND 4),
    unlock_note   TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX idx_socratic_sessions_project_status
    ON socratic_sessions (project_id, status, created_at);

CREATE TABLE socratic_turns (
    id                         TEXT PRIMARY KEY,
    session_id                 TEXT NOT NULL REFERENCES socratic_sessions(id),
    level                      INTEGER NOT NULL CHECK (level BETWEEN 1 AND 4),
    hint_text                  TEXT NOT NULL,
    job_id                     TEXT NOT NULL REFERENCES jobs(id),
    guard_passed               INTEGER NOT NULL CHECK (guard_passed IN (0, 1)),
    guard_violations_json      TEXT NOT NULL DEFAULT '[]',
    retrieval_context_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at                 TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (session_id, level)
);

CREATE INDEX idx_socratic_turns_session_level
    ON socratic_turns (session_id, level);
CREATE INDEX idx_socratic_turns_job ON socratic_turns (job_id);
