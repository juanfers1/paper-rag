# ADR-018 — Retrieval signal architecture

Status: accepted (PR-2)

A `RetrievalSignal` is a named, local, deterministic ranker:
`retrieve(query, top_k) -> list[SignalHit]`. Three implementations, one per reserved
signal value: `lexical` — SQLite FTS5 (BM25 ranking built into stdlib SQLite; no new dependency,
consistent with ADR-011) over a new `chunk_fts` table fed by the same code path as `add_chunks`
and backfillable with `paper-rag index rebuild-lexical`; `statement` — a second Chroma collection
(`statements`) holding one embedding per *validated* ProofUnit statement, synced idempotently by
unit id from SQLite (the ProofUnit store remains canonical; Chroma is derived state and can always
be rebuilt); `technique` — matching the query against technique-card `techniques` + `summary`
via embeddings over cards (same local embedder), candidates being the cards' ProofUnits. Signals
that have no data (no validated units, no cards) return empty lists — they never fail the query.

Prescriptive details (do not redesign): migration `0004_lexical_index.sql` creates FTS5 table
`chunk_fts(chunk_id UNINDEXED, paper_id UNINDEXED, chunk_index UNINDEXED, start_index UNINDEXED,
parser_version UNINDEXED, text, tokenize='unicode61')` — no triggers (chunks live in Chroma, not
SQLite, so there is nothing to trigger on); the `add_chunks` code path inserts into `chunk_fts`
in the same call that adds to Chroma, keyed idempotently by `chunk_id` (delete-then-insert).
`rebuild_lexical_index` drops and refills from the Chroma collection. Lexical rank = FTS5
`bm25(chunk_fts)` ordering; user queries pass through an escaping helper (quote terms so FTS5
syntax characters in user input can never raise). Derived Chroma collections: `statements`
(id = proof_unit id) and `technique_cards_idx` (id = card id); sync = upsert-by-id for current
rows, delete-by-id for rows whose unit is no longer `validated` / whose card no longer exists;
every sync function returns a `SyncReport {added, updated, removed, total}` and is a no-op on
an unchanged second run.
