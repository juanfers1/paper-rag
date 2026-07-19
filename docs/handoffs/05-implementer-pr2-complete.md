# Handoff 05 — PR-2 implementation complete

Branch: `pr-2`, based on merged PR-1 commit `8362ba2`.

Milestone commits:

- `b799d79` — PR-2 plan and ADR-018..023;
- `14a2b2f` — three required PR-1 review fixes;
- `a99e4cd` — P0 migration/config scaffolding;
- `4147909` — P1 lexical FTS5 signal;
- `42eda65` + `3d9e79f` — P2 statement signal and checkpoint formatting/hardening;
- `b24e829` — P3 technique signal;
- `8bba694` — P4 candidate normalization and RRF;
- `0b78d9c` — P5 experimental gate and calibration;
- `1399b07` — P6 fusion evaluation and comparison;
- `d7c58b8` — P7 CLI, abstention behavior, and runbook;
- this handoff commit — P8 hardening and delivery artifacts.

The detailed final summary, files, commands, results, limitations, and next-PR recommendation are in
[`docs/delivery/pr2-delivery.md`](../delivery/pr2-delivery.md).

## Acceptance verification

Verified from the clean PR-2 clone with Python 3.12.13 after `pip install -e ".[dev]"`:

- pytest: 159 passed, network-free default suite;
- `ruff check .`: passed;
- `ruff format --check .`: passed;
- mypy: passed for 56 production source files;
- empty DB 0001→0004 and PR-1 DB 0001/0002/0003→0004: passed;
- installed root/index/eval/ask help: passed;
- fixture baseline + fusion + compare flow: passed;
- fusion gate abstention with zero provider construction/calls: passed.

## Delivered behavior

1. Lexical BM25, statement embeddings, and technique-card embeddings are local-only deterministic
   signals that degrade to empty ranklists when they have no data.
2. Derived indexes rebuild/sync idempotently; rejected units and deleted canonical records are
   excluded or removed according to ADR-018.
3. Normalization maps parser-matched overlapping chunks to validated ProofUnits and merges the best
   rank per signal. RRF is unweighted, uses `k=60`, and breaks ties by candidate ID.
4. Every gate decision is persisted. The calibration sweep is dev-only, requires a completed run,
   renders the prescribed grid, and never applies thresholds.
5. Fusion evaluation persists all signal and RRF rows atomically per example, resumes completed
   examples, isolates failures, records signal ranks and gate/fusion snapshots, and costs zero API.
6. Comparison refuses different datasets/splits or running runs and renders all ADR-022 metrics,
   provenance fields, parser version, signal contribution, and gate settings per column.
7. `ask` defaults to baseline. Fusion abstention returns a separate typed response, persists the
   full decision on an `ask` job, and never constructs or calls a provider.
8. CLI and runbook cover index maintenance, baseline/fusion runs, reports, comparison, calibration,
   and controlled fusion-mode exercise.

## Plan decisions and adaptations

1. The owner instruction to continue accepted the plan recommendations already encoded in P0:
   RRF `k=60`, balanced-accuracy calibration display, and baseline as the `ask` default.
2. Observe-mode thresholds accept every non-empty result; no-candidate queries still abstain to
   preserve the no-ungrounded-provider-call amendment.
3. Baseline `Answer` and request serialization remain pinned by regression test. Fusion abstention
   has its own model rather than expanding the legacy response.
4. Handoff numbering is 05 because handoff 04 was consumed by the segmentation planner note.
5. No automatic index sync is hidden in evaluation; canonical-state changes are followed by the
   explicit, auditable index commands documented in the runbook.

## Scope and operational limits

The real-corpus ×50/`analogies-v1` re-evaluation and owner-selected gate thresholds were not
fabricated; fixtures prove the machinery, while the runbook drives the real run. No final taxonomy,
weighted/learned fusion, definitive gate, concepts/discovery, external search, socratic engine,
Lean, GUI, MCP, authentication, Postgres, or deployment was implemented.
