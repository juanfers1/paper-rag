# Hardening card S04 — Enforce collection isolation before provider serialization

**Card:** S04 from `docs/plans/forensic-remediation-roadmap.md`.
**Branch:** `agent/s04-collection-isolation`, from owner-merged, green `main` after PR #20.
**Scope authority:** the roadmap S04 entry is authoritative; this plan records the implemented
interfaces and evidence without expanding into S05+ or retrieval-ranking work.

## Entry gate

- S01, S03, and S07 are owner-merged.
- PR #20 restored a green dependency/advisory baseline and was owner-merged before this branch.
- The implementation was isolated from the owner's dirty working checkout in a dedicated
  worktree based on the verified PR #20 merge commit.

## Reproduced defects

Before S04, all shared retrieval stores were global: `VectorStore.query`, `ChunkFtsIndex.search`,
`EmbeddingIndex.query`, every `RetrievalSignal.retrieve`, and `fused_retrieve` accepted no
collection scope. Ask serialized whatever those calls returned, Socratic loaded frozen ProofUnit
ids without a collection check, evaluation reused the same paths, and formalization's provider
policy accepted a nullable collection name. A deliberately leaky signal could return a private
candidate first and fusion would preserve it. Citation display trusted shared-index title/author
metadata rather than the selected collection's canonical source row.

The red-first adversarial fixtures used a mixed public/private shared Chroma index, a private
chunk that ranked first, distinctive private ids/text/title/author/proof/technique canaries, and a
fake signal that deliberately ignored its scope parameter. Those canaries reached unscoped
retrieval before the implementation.

## Implementation

- Require `CollectionScope` on main Chroma, FTS, statement, technique, fusion, baseline,
  Socratic, formalization-policy, and evaluation paths.
- Push `allowed_paper_ids` into Chroma/FTS queries; re-check returned signal hits, normalized
  fusion candidates, ProofUnits, and final excerpts.
- Resolve the literal `default` collection through ADR-042 in CLI/GUI callers. Missing and legacy
  nullable session scope fails closed; no implicit data-plane default exists.
- Hydrate citations from the exact scoped `source_documents` row.
- Serialize selected excerpts as escaped JSON lines inside one explicit untrusted-data block in
  user content. Keep retrieved data out of system/tool authority.
- Enforce configured byte and conservative token ceilings, and persist only ids that survived
  final serialization.
- Re-check persisted collection allowed-model/retention policy in `PolicyEngine` before provider
  construction/send. Empty scope yields Ask abstention, Socratic refusal, or formalization policy
  rejection with zero provider calls.
- Keep S01's remote-provider and untrusted-PDF/host-Lean production capabilities unchanged.

## Adversarial evidence

`tests/test_s04_collection_isolation.py` covers:

1. a public query cannot return the private top-ranked Chroma chunk;
2. baseline and fusion captured provider payloads, metadata, citations, and logs contain zero
   private canaries even when a fake signal leaks them;
3. a scoped public chunk id that collides with a private ProofUnit id cannot substitute the
   private statement/proof at final fusion serialization or fusion-evaluation scoring;
4. the fusion service independently removes a leaky signal's private ranklist entry/candidate;
5. Socratic frozen context, final prompt, and metadata contain only the public ProofUnit while
   private statement/proof/technique canaries exist in the same repositories;
6. Socratic evaluation persists only the ids that survive final serialization and constructs no
   provider for a fully size-filtered higher-level context;
7. formalization provider payloads contain no corpus canaries and empty scope stops before
   provider construction;
8. persisted allowed-model and retention-class scope snapshots are re-authorized at send time;
9. delimiter-forging text is escaped and both configured ceilings hold;
10. empty Ask scope makes no provider call.

Existing CLI, GUI, evaluation, containment, and 64-request concurrency fixtures were updated to
create canonical collection membership instead of relying on unscoped vector presence. The
Socratic empty-context expectation is now a no-provider refusal at every level.

## Merge gate

- S04 security canaries green.
- Full pytest suite green with only documented platform skips.
- Security and concurrency marker groups green.
- `mypy`, Ruff check, and Ruff format check green.
- Frozen lock, advisory exception validation, `pip check`, and advisory scan green.
- Exact live PR head CI must complete successfully before Sol review/owner merge.

## Non-goals and exit gate

No picker redesign (S15), ranking/performance tuning (S17), S05+ implementation, schema
migration, or production egress enablement. Remote RAG remains disabled until the complete roadmap
exit chain S03+S04+S07+S08+S09B+S10 is satisfied and explicitly enabled.

## Local validation

Validated from a fresh Python 3.12 environment installed with `--require-hashes` from the merged
macOS lock, then the project installed editable with `--no-deps --no-build-isolation`:

- full suite: 621 collected, 618 passed, 3 documented platform skips;
- security group: 160 selected, 159 passed, 1 platform skip;
- concurrency group: 15 selected, 14 passed, 1 platform skip;
- S04 module: 10 passed;
- mypy clean over 88 source files; Ruff check and format clean over 147 files;
- macOS lock: 159 pinned requirements, all hashed; `pip check` clean;
- advisory exceptions valid; `pip-audit`: no known vulnerabilities, one reviewed ignore.

Linux frozen-install, exact-head CI, and live PR review remain the authoritative remote merge gate.
