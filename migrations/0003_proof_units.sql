-- PR-1 proof segmentation and technique cards. 0002 is already published as
-- eval provenance, so this append-only migration uses the next available number.

CREATE TABLE proof_units (
    id                   TEXT PRIMARY KEY,
    source_document_id   TEXT NOT NULL REFERENCES source_documents(id),
    paper_id             TEXT NOT NULL,
    statement_text       TEXT NOT NULL,
    proof_text           TEXT NOT NULL,
    char_start           INTEGER NOT NULL CHECK (char_start >= 0),
    char_end             INTEGER NOT NULL CHECK (char_end > char_start),
    statement_char_start INTEGER NOT NULL CHECK (statement_char_start >= 0),
    statement_char_end   INTEGER NOT NULL CHECK (statement_char_end > statement_char_start),
    proof_char_start     INTEGER NOT NULL CHECK (proof_char_start >= 0),
    proof_char_end       INTEGER NOT NULL CHECK (proof_char_end > proof_char_start),
    statement_kind       TEXT NOT NULL CHECK (
        statement_kind IN ('theorem', 'lemma', 'proposition', 'corollary', 'other')
    ),
    parser_version       TEXT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'proposed' CHECK (
        status IN ('proposed', 'validated', 'rejected')
    ),
    job_id               TEXT NOT NULL REFERENCES jobs(id),
    metadata_json        TEXT NOT NULL DEFAULT '{}',
    created_at           TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at           TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (paper_id, char_start, char_end, parser_version)
);

CREATE INDEX idx_proof_units_paper_status
    ON proof_units (paper_id, status, char_start);
CREATE INDEX idx_proof_units_job ON proof_units (job_id);

CREATE TABLE technique_cards (
    id                   TEXT PRIMARY KEY,
    proof_unit_id        TEXT NOT NULL REFERENCES proof_units(id),
    job_id               TEXT NOT NULL REFERENCES jobs(id),
    techniques_json      TEXT NOT NULL,
    summary              TEXT NOT NULL,
    evidence_quotes_json TEXT NOT NULL,
    taxonomy_version     TEXT NOT NULL,
    metadata_json        TEXT NOT NULL DEFAULT '{}',
    created_at           TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at           TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (proof_unit_id, taxonomy_version)
);

CREATE INDEX idx_technique_cards_job ON technique_cards (job_id);
