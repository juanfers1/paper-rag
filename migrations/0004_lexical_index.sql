-- PR-2 lexical retrieval signal (ADR-018). FTS5 over chunk text with BM25 ranking
-- from stdlib SQLite — no new dependency (ADR-011). Chunks canonically live in Chroma,
-- so there are no triggers: the add_chunks code path feeds this table (delete-then-insert
-- keyed by chunk_id) and `paper-rag index rebuild-lexical` can refill it from Chroma.
-- Append-only migration (ADR-003).

CREATE VIRTUAL TABLE chunk_fts USING fts5(
    chunk_id       UNINDEXED,
    paper_id       UNINDEXED,
    chunk_index    UNINDEXED,
    start_index    UNINDEXED,
    parser_version UNINDEXED,
    text,
    tokenize='unicode61'
);
