# ADR-042 — Collection identity as a data-plane invariant

Status: accepted (S03)

## Context

ADR-037 gives `CollectionConfig.visibility` a single enforcement point
(`gui/access.py::assert_collection_accessible`), and is explicit about what it is:

> Under single-user/no-auth this is **surface control, not per-identity authorization**.

That gate decides whether a collection *name* appears in a listing/picker and whether an
explicit opt-in is required to select a `private` one. It does not, and was never meant to,
decide which rows of `source_documents`/derived data a resolved collection selection is actually
allowed to touch. Two data-plane defects follow directly from that gap, both confirmed by reading
the repository layer (`db/repos.py`) rather than assumed:

1. `CollectionsRepo.get_by_name(name)` queries `WHERE name=?` with **no project filter**,
   `ORDER BY created_at LIMIT 1`. `collections.name` is only unique per-project
   (`UNIQUE(project_id, name)`, `migrations/0001_init.sql`), so two different projects may each
   have a collection called e.g. `"reading-group"`; this method silently picks one.
2. `SourceDocumentsRepo.get_by_external_id(external_id)` queries `WHERE external_id=?` globally.
   `external_id` (`paper_id`, `sha256(file_bytes)[:16]`) is only unique **within** a collection
   (`UNIQUE(collection_id, external_id)`), so the same paper hash can be ingested into two
   different collections — a public mirror and a private annotated copy, for instance — with
   different `title`/`metadata_json`. This method returns whichever row SQLite hands back, which
   can attribute one collection's citation metadata to a query answered from a different one.

`assert_collection_accessible` additionally documents, and relies on, a deliberate bypass:

> `None` and `"default"` (the configured default collection) are always accepted; the engine
> resolves them.

That is correct for a *listing* gate (a picker legitimately has an implicit-default option), but
the roadmap's finding-to-card table maps "cross-collection/project retrieval and provider egress"
to S01/S03/S04/S07 as a data-integrity problem, not a UI problem — so a data-plane authorization
decision must not inherit a UI convenience default.

## Decision

Collection identity is a **data-plane invariant**, enforced independently of ADR-037's surface
control, by a single fail-closed value type: `CollectionScope`
(`src/paper_rag/collection_scope.py`), carrying `project_id`, `collection_id` +
`collection_name`, the collection's configured `allowed_models`/`allowed_retention_classes`
policy, and `allowed_paper_ids` — the exact set of `source_documents.external_id` rows that
belong to that `(project_id, collection_id)` pair, queried narrowly
(`SourceDocumentsRepo.list_external_ids_for_collection`).

`CollectionScope` is resolved by one function, `resolve_collection_scope`, with these fail-closed
rules:

- `project_id` is mandatory. `None`, empty, or unknown raises `CollectionScopeError`
  (`errors.py`, subclasses `ConfigError`).
- The caller must supply exactly one of `collection_id` / `collection_name`; neither given, both
  given and disagreeing, an unknown value, or a `collection_id` that resolves to a *different*
  project than the one claimed — all raise the same `CollectionScopeError`. The error does not
  distinguish "collection does not exist" from "collection exists but not in this project", so it
  cannot be used to enumerate collection identity across projects.
- There is **no** `None`-or-`"default"` bypass. The collection literally named `"default"`
  (created by `db/bootstrap.py::ensure_bootstrap` for every project) is resolved through the
  exact same narrow, project-scoped query as any other name and carries no special authorization
  meaning at this layer. ADR-037's listing-time default remains valid for pickers; it is simply
  never consulted by `resolve_collection_scope`.
- Membership resolution uses new narrow repository queries scoped by `project_id`/`collection_id`
  (`CollectionsRepo.get_by_id`, `CollectionsRepo.get_by_project_and_name`,
  `SourceDocumentsRepo.get_by_collection_and_external_id`,
  `SourceDocumentsRepo.list_external_ids_for_collection`) — never the existing unscoped
  `get_by_name`/`get_by_external_id`, which are left in place, unmodified, for the call sites
  that still legitimately use them for listing/display (`gui/access.py`).
- `CollectionScope` is immutable all the way down, not just at the top level: policy fields
  (`allowed_models`, `allowed_retention_classes`) are `tuple[str, ...] | None`, and
  `allowed_paper_ids` is a `frozenset`. `model_config(frozen=True)` alone only blocks
  reassigning a field; it does not stop in-place mutation of a mutable value already stored in
  one, so a `list`-typed policy field would let a caller widen a resolved authorization object
  in memory after the fact. An explicit empty policy (`allowed_models: []`, deny every model) is
  a distinct, meaningful value from an unset policy (`None`, unrestricted) and is preserved as
  such end-to-end, from `db/bootstrap.py`'s config-to-DB serialization through
  `resolve_collection_scope`'s DB-to-`CollectionScope` read.

### Provenance is not authorization

`proof_units.source_document_id` and any `source_document_id` metadata added to a derived index
in S03 (`statements`, `technique_cards_idx`) are **provenance**: evidence of which specific
`source_documents` row a candidate was produced from. They are never treated as evidence that the
*current caller* is authorized to see that candidate. Authorization is decided exclusively by
`resolve_collection_scope` against the caller's own selected `project_id`/`collection_id` —
never inferred from an id a candidate happens to carry. (Applying this as an actual retrieval
filter is S04; S03 establishes the invariant and the data it needs.)

### Shared-index display metadata is non-authoritative

`title`/`authors`/`source_path` written once into the main Chroma chunk store at ingestion
(`core/vectorstore.py::VectorStore.add_chunks`) are a display cache, not a citation source of
truth: they cannot distinguish which collection a chunk's owning paper belongs to when the same
`paper_id` exists in more than one. Citation rendering must hydrate `title`/`authors`/
`source_path` from the canonical `source_documents` row for the *selected* scope
(`hydrate_source`, `get_by_collection_and_external_id`) rather than from shared-index metadata.

## Consequences

- Every future retrieval-scoping card (S04) has one resolver to call, not a scattered set of
  `WHERE name=?`/`WHERE external_id=?` lookups to re-audit individually.
- `CollectionsRepo.get_by_name` and `SourceDocumentsRepo.get_by_external_id` remain valid for
  their existing, narrower purposes (name-only listing lookups; single-collection deployments
  where global uniqueness happens to hold) — this ADR does not deprecate them, it scopes where a
  data-plane authorization decision is allowed to use them (nowhere).
- `CollectionScope` resolution has no dependency on the GUI/CLI; it is exercised the same way in
  both, and in tests, against a plain `sqlite3.Connection`.
- No schema migration: `CollectionScope` is a read-time projection over existing tables. S03
  reserves ADR-042 but no migration number (per the roadmap's reserved-artifact table).

## Alternatives rejected

- **Reuse `assert_collection_accessible` for authorization.** Rejected: it is explicitly a
  surface-visibility gate (ADR-037), it accepts `None`/`"default"` by design, and conflating the
  two would mean a picker convenience default silently becomes a data-authorization default.
- **Make `external_id`/`paper_id` globally unique instead of adding scoped queries.** Rejected:
  it would forbid the legitimate case of the same paper existing in two collections with
  independent metadata, and would require a migration touching the append-only 0001-0006 range,
  which is out of scope for S03 (and not needed — the existing `UNIQUE(collection_id,
  external_id)` constraint is already correct; the bug was in the *query*, not the schema).
- **Filter retrieval now, in the same card.** Rejected by the roadmap's own S03/S04 split: S03
  builds the scope and its data; S04 is the card that requires it on every signal and re-checks
  it before provider serialization.
