# Hardening card S03 — Build canonical collection scope and scoped derived indexes

**Card:** S03 from `docs/plans/forensic-remediation-roadmap.md` (Block B).
**Directive:** PR #17 (S02B post-merge corrective) is Sol-approved and owner-merged into `main`
at `3020320`; required CI on that head is `completed/success`. This branch is cut from that exact
commit.
**Branch:** `fix/s03-canonical-collection-scope`, off latest green `main` (`3020320`).
**Scope authority:** this per-card plan refines interfaces only; the umbrella roadmap card (S03
entry, lines 351-397) is the outcome/scope authority and may not be expanded here.

## Entry gate

- S02B corrective (PR #17) Sol-approved and owner-merged; live-head CI `completed/success`
  verified on GitHub before branching (run `CI #71` on commit `3020320`).
- Branched from that exact `origin/main` tip, not a cached/stale local ref.
- Local baseline before any S03 change (subset runnable outside the project's pinned Python 3.12
  toolchain — see "Validation environment" below): **233 passed, 2 skipped**.

## Objective

Resolve one explicit, fail-closed project/collection identity — `CollectionScope` — and the
canonical paper membership needed to filter retrieval later (S04). S03 does **not** apply that
filter to any retrieval path; it only builds the scope resolver, the narrow repository queries
it needs, canonical-source citation hydration, and scoped identity metadata + an idempotent
resync for the two derived Chroma indexes (`statements`, `technique_cards_idx`).

## Why now — the two latent cross-scope bugs this card closes

Reading the existing repository layer turned up two concrete defects that match the roadmap's
"cross-collection/project retrieval" finding, both reproduced red-first in
`tests/test_collection_scope.py` before any fix:

1. **`CollectionsRepo.get_by_name`** (`db/repos.py`) queries `WHERE name=?` with no project
   filter and `ORDER BY created_at LIMIT 1` — if two projects each have a collection named e.g.
   `"reading-group"`, this silently returns whichever was created first, from either project.
   `CollectionScope` resolution never calls this method; it requires an explicit `project_id`
   and resolves membership with a narrow, project-scoped query.
2. **`SourceDocumentsRepo.get_by_external_id`** queries `WHERE external_id=?` globally.
   `external_id` (`paper_id`) is only unique **within** a collection
   (`UNIQUE(collection_id, external_id)` in `migrations/0001_init.sql`) — the same PDF hash can
   legitimately be ingested into two different collections (e.g. a public mirror and a private
   annotated copy) with different `title`/`metadata_json`. `get_by_external_id` returns
   whichever row SQLite hands back first, which can leak one collection's title/authors into a
   citation rendered for a completely different, unrelated collection. Citation hydration in this
   card uses a new `get_by_collection_and_external_id(collection_id, external_id)` method instead,
   scoped by the exact collection the caller selected.

Neither existing method is modified or removed (S03 does not touch retrieval paths that still
use them, e.g. `gui/access.py`'s ADR-037 visibility gate) — new, narrow methods are added
alongside them, and every new code path in this card uses only the narrow methods.

## Design

### 1. `CollectionScope` (new module `src/paper_rag/collection_scope.py`)

```python
class CollectionScope(BaseModel):  # frozen, extra="forbid"
    project_id: str
    collection_id: str
    collection_name: str
    allowed_models: list[str] | None
    allowed_retention_classes: list[str] | None
    allowed_paper_ids: frozenset[str]  # == source_documents.external_id for this collection
```

`resolve_collection_scope(conn, *, project_id, collection_id=None, collection_name=None)` is the
single fail-closed entry point:

- `project_id` is required and must be non-empty; `None`/`""` raises `CollectionScopeError`
  (new, subclasses `ConfigError`) — never resolves to an implicit/default project.
- Exactly one of `collection_id` / `collection_name` must be given; both `None`, or both given
  and disagreeing, raises. There is **no** "`None` means the configured default collection"
  behavior here — that bypass (present today in `gui/access.py::assert_collection_accessible`,
  which is an ADR-037 *listing/visibility* gate, not a data-plane authorization decision) is
  deliberately not replicated. The literal collection named `"default"` created by
  `db/bootstrap.py::ensure_bootstrap` is only ever resolved by going through the same narrow,
  project-scoped lookup as any other name — it carries no special authorization meaning here.
- `collection_id` given: looked up by `CollectionsRepo.get_by_id`; if the row's `project_id`
  does not match the caller's `project_id`, this is a scope **mismatch** (the collection exists,
  but not for this project) and fails closed exactly like "unknown" — the error message does not
  distinguish the two cases, so a caller cannot use it to enumerate collection ids across
  projects.
- `collection_name` given: looked up by the new `CollectionsRepo.get_by_project_and_name`
  (`WHERE project_id=? AND name=?`, matching the `UNIQUE(project_id, name)` constraint) — never
  the existing unscoped `get_by_name`.
- On success, `allowed_paper_ids` is populated from the new
  `SourceDocumentsRepo.list_external_ids_for_collection(collection_id)` — an exact,
  narrow, `WHERE collection_id=?` query. `source_document_id` (a specific `source_documents.id`
  FK carried by `proof_units`/citations) is never treated as authorization by itself: it is
  provenance evidence about *where a row came from*, and a caller's scope is decided solely by
  `resolve_collection_scope`, never inferred from a `source_document_id` a candidate happens to
  carry.

### 2. Canonical citation hydration

`hydrate_source(conn, scope, paper_id) -> HydratedSource | None` in the same module looks up
`SourceDocumentsRepo.get_by_collection_and_external_id(scope.collection_id, paper_id)` and
returns `title`/`authors`/`source_path` from that row only, or `None` if the selected collection
has no such paper. Chroma/FTS chunk metadata `title`/`authors`/`source_path` (written once at
ingestion, in `core/vectorstore.py::VectorStore.add_chunks`) is documented as **non-authoritative
display cache** — a first-ingestion race or a later per-collection retitle must not leak through
it. This card adds the hydration function; wiring it into every citation-rendering call site is
S04/S15 (out of scope here — S03 is not changing the GUI).

### 3. Narrow repository queries (additive, `db/repos.py`)

- `CollectionsRepo.get_by_id(collection_id) -> Row | None`
- `CollectionsRepo.get_by_project_and_name(project_id, name) -> Row | None`
- `SourceDocumentsRepo.get_by_collection_and_external_id(collection_id, external_id) -> Row | None`
- `SourceDocumentsRepo.list_external_ids_for_collection(collection_id) -> frozenset[str]`

No existing method's SQL or signature changes.

### 4. Paper/source identity on the derived indexes + idempotent resync (`retrieval/sync.py`)

Today, `sync_statement_index` stores `paper_id` in the `statements` Chroma collection's metadata
(trusting `proof_units.paper_id` without checking it resolves to a real row), and
`sync_technique_index` stores **no** paper/source identity at all in `technique_cards_idx` (it
only stores `proof_unit_id`/`taxonomy_version`; a caller has to join back through SQLite to learn
which paper a card belongs to). Both are extended to:

- Join through `ProofUnitsRepo`/`SourceDocumentsRepo` and add `source_document_id` (statements)
  and `paper_id` + `source_document_id` (technique cards) to the upserted Chroma metadata.
- **Quarantine** — emit zero candidates for, not index with blank/trusted-blindly metadata — any
  unit/card whose `paper_id` does not resolve to *some* `source_documents` row, or whose
  `source_document_id` is dangling. This reuses existing `paper_id` metadata already present on
  the main Chroma/FTS chunk stores (`core/vectorstore.py`, `retrieval/signals.py::ChunkFtsIndex`)
  — no re-embedding of the paper corpus is needed or performed; only the two small derived
  collections (`statements`, `technique_cards_idx`) gain columns, via the existing idempotent
  upsert-by-id path.
- A new `scope_resync_report(deps) -> ScopeResyncReport` (dry run, no writes) classifies every
  current desired candidate as `add` / `update` / `remove` / `quarantine(reason)` before anything
  is touched — this is the "dry-run compatibility report" the merge gate requires. A new
  `resync_derived_indexes(deps) -> ScopeResyncReport` performs the same classification and then
  applies it, reusing the existing per-id `upsert`/`delete` calls, so it is idempotent by
  construction: an unchanged second run reports all-zero and writes nothing (Chroma
  `collection.upsert`/`.delete` are themselves idempotent by id).
- **Restart/partial failure:** because every write is upsert/delete keyed by a stable id and the
  desired-state computation is a pure read of canonical SQLite + existing Chroma state, an
  interrupted `resync_derived_indexes` run (process killed mid-loop) leaves some candidates
  already converged and some not yet touched; re-running from the top recomputes the same desired
  set and only re-applies what is still outstanding. There is no separate resumption checkpoint
  to manage or that can drift from reality.
- New CLI command `paper-rag index resync-scope [--dry-run]` (in `cli.py`, alongside the existing
  `index sync-statements`/`sync-techniques`) prints the report; `--dry-run` never writes.

### 5. Errors

`CollectionScopeError(ConfigError)` added to `errors.py`, next to the other narrow error types.

## Out of scope (explicit, matches roadmap + owner brief)

- Applying `CollectionScope` as a retrieval filter on any signal (baseline, fusion, lexical,
  statement, technique, Socratic, formalization) — that is S04.
- Re-enabling `capabilities.remote_rag_generation` (still `Literal[False]` from S01).
- Any GUI change (picker, template, route).
- `PROOF_*` statuses.
- Migrations 0001-0006 (untouched); S03 has ADR-042 but reserves no migration number (per
  roadmap's reserved-artifact table).
- Dependency changes.
- Phase 0a / research / PDF / TeX / translation / planning files already untracked in the owner's
  checkout — this branch is a clean clone from `origin/main` and never had them to begin with.

## Required tests (red-first, `tests/test_collection_scope.py` + additions to
`tests/test_retrieval_signals.py` / `tests/test_db.py`)

1. Scope resolution distinguishes two projects that each have a collection with the same name,
   and two collections (in different projects) that each ingested a source document with the
   same `paper_id`/`external_id`.
2. Hydrated citation title/authors always come from the selected collection's row, even when
   another collection has a different title for the same `paper_id`.
3. `project_id=None`, unknown `project_id`, unknown `collection_id`/`collection_name`, a
   `collection_id` that belongs to a different project than claimed, both selectors `None`, and
   `collection_name="default"` resolved without an explicit, valid `project_id` — all raise
   `CollectionScopeError`; none silently resolve to a scope. A direct comparison test shows the
   old `CollectionsRepo.get_by_name` *would* silently return a row for the ambiguous-name case,
   demonstrating why the new resolver does not use it.
4. `resync_derived_indexes` run twice in a row: the second run's report is all-zero
   (`add=update=remove=0`) — true no-op.
5. `resync_derived_indexes` interrupted after N of M candidates (simulated via a wrapped index
   that raises after N upserts) and re-run to completion converges to the same end state as an
   uninterrupted run.
6. A `proof_unit` row inserted with a `paper_id` that has no matching `source_documents` row
   (constructed via direct SQL, bypassing the repo layer, to simulate legacy/corrupt data)
   produces **zero** derived candidates for that unit, not a candidate with blank identity.
7. Existing main Chroma/FTS chunks (already carrying `paper_id` from ingestion) are read and
   scoped through `list_external_ids_for_collection` without calling `add_chunks`/re-embedding —
   asserted via an embedder call-count spy that stays at zero during resync.
8. Cross-scope metadata canary: seed two collections under two projects with the same `paper_id`
   but different titles/authors/proof statements; assert zero leakage of collection A's
   title/author/statement text into any `CollectionScope`/hydration/resync result computed for
   collection B.

## Merge gate (roadmap S03, verbatim)

- Every resolved scope has exactly one project and collection identity.
- Unknown, ambiguous, missing, or default resolution produces no scope.
- Derived candidates missing `paper_id`/source identity produce zero candidates.
- Cross-scope citation metadata canaries produce zero leaks.
- Existing corpus embeddings are not rebuilt.
- Dry-run/resync behavior is deterministic, resumable, and idempotent.

## Validation environment (documented limitation)

This sandbox cannot install the project's pinned Python 3.12 toolchain (no root for `apt`, and
the network proxy allowlist blocks the GitHub release-asset host a standalone Python 3.12 build
would come from). Two files already require Python >=3.11/3.12 syntax unrelated to this card
(`cli.py`'s PEP 695 generic function, `socratic/contracts.py`'s PEP 695 type alias), so the parts
of the suite that import them cannot be collected locally.

Everything this card touches (`db/repos.py`, `retrieval/sync.py`, the new
`collection_scope.py`, and their tests) is Python-3.10-compatible and was actually run — red
before the corresponding implementation commit, green after — in a local Python 3.10 venv
against the pinned dependency versions from `requirements/linux-py312.txt` (`pydantic==2.13.4`,
`chromadb==1.5.9`, `pytest==9.1.1`, etc.), with two `enum.StrEnum`/`datetime.UTC` polyfills
(3.11 stdlib additions, needed transitively by unrelated modules on the import path, never part
of the shipped package) applied only inside that throwaway venv. The full official gate list
(`pip check`, `python -m pytest`, `security_regression`/`concurrency` markers, `mypy`, `ruff
check`/`format --check`, lock verification, advisory exceptions, `pip-audit`) runs on the real
Python 3.12 lock in required GitHub Actions CI on the pushed PR head, per rule #8 — that CI run
is the durable evidence cited in the PR, not this local venv.

## Milestones

1. **M1 — Failing tests.** `tests/test_collection_scope.py` reproducing all named defects
   (rule #2). Commit red against Python 3.10 sanity venv.
2. **M2 — `CollectionScope` + narrow repo queries + `CollectionScopeError`.** Resolution/error
   tests go green; hydration/resync tests still red (nothing to hydrate/resync from yet).
3. **M3 — Citation hydration.** Cross-scope hydration tests go green.
4. **M4 — Derived-index identity metadata + resync + dry-run report + CLI command.** Remaining
   tests go green.
5. **M5 — ADR-042.** Written alongside M2 (data-plane invariant is fixed before the code that
   implements it, not documented after the fact).
6. **M6 — Full available local suite + PR.** Full pytest (local-capable subset) / ruff /
   format / mypy green here; open one S03 PR for Sol review with required GitHub Actions CI
   green on the live head. Claude does not merge.

## Compatibility / migration / rollback

- **Schema:** no migration (S03 has ADR-042 but reserves no migration number per the roadmap's
  reserved-artifact table). All new repository methods are read-only `SELECT`s over existing
  tables/columns.
- **Chroma:** additive metadata keys (`source_document_id` on `statements`; `paper_id` +
  `source_document_id` on `technique_cards_idx`) via the existing idempotent upsert-by-id path.
  No collection is dropped or recreated; no embedding call is made for any candidate whose
  document text is unchanged (existing `sync_*` diff-by-document-text behavior is preserved
  verbatim).
- **Backward compat:** `sync_statement_index`/`sync_technique_index` keep their existing
  signatures (`SyncDeps` gains one new optional field, `source_documents`) but now require that
  field to be supplied — this is a deliberate, minimal tightening applied in the same commit
  as every in-repo caller (`cli.py::_sync_deps`, the two test fixtures in
  `tests/test_retrieval_signals.py`), not a silently breaking change to an external contract;
  `retrieval/sync.py` has no consumer outside this repository. `resync-scope` is a new, separate
  command. `CollectionsRepo.get_by_name` and `SourceDocumentsRepo.get_by_external_id` are
  untouched — nothing that currently uses them (`gui/access.py`, `core/ask.py`, CLI listing
  commands) changes behavior in this card.
- **Rollback:** revert the S03 commit(s); no data migration to undo, since no schema changed and
  the only new persisted state is additive Chroma metadata that non-S03 code never reads.
