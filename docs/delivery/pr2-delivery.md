# PR-2 delivery note

## Summary

PR-2 delivers three deterministic local retrieval signals (`lexical`, `statement`, `technique`),
proof-level candidate normalization, unweighted Reciprocal Rank Fusion, an explicitly experimental
relevance/abstention gate, persisted fusion evaluation, calibration and comparison reports, and
the complete CLI/runbook workflow. It also closes the three PR-1 review findings required by the
entry gate.

The architecture was adapted in these bounded ways:

- the new FTS5 migration is append-only `0004_lexical_index.sql`, after PR-1 migration 0003;
- RRF uses the recommended `k=60`, calibration displays balanced accuracy, and `ask` remains
  baseline by default until real-corpus evidence supports switching;
- gate defaults observe every non-empty fused result, while an empty result still abstains because
  it cannot ground a provider request;
- baseline `Answer` and its generation request remain unchanged; fusion abstention uses a separate
  response model so compatibility is not silently altered;
- the already-committed P2 checkpoint also retains fenced-JSON tolerance and a 4096-token
  segmentation request limit recorded in handoff 04; it does not relax ProofUnit span validation.

Not implemented: final/learned gate calibration, per-signal weights, learned fusion, final technique
taxonomy, concepts/discovery, external paper search, socratic engine, Lean execution, GUI, MCP,
authentication, Postgres, or deployment. The operational real-corpus ×50 re-evaluation remains an
owner-run outcome; this PR proves the full machinery on committed fixtures.

Pending risks:

- gate thresholds are deliberately uncalibrated until the owner runs the dev sweep on real data;
- segmentation now uses `max_tokens: 4096`, which re-keys its jobs: the first post-upgrade segment
  run makes one fresh provider call per paper, while repeated-boundary results retain deterministic
  IDs and supersede prior units instead of duplicating them;
- statement/card indexes require explicit sync after canonical SQLite changes;
- Chroma and FTS writes are not one cross-store transaction, but `rebuild-lexical` deterministically
  repairs drift from canonical Chroma state;
- no live provider/API call or real embedding-model download was needed for acceptance.

## Main files modified

- `migrations/0004_lexical_index.sql` — derived FTS5 chunk index.
- `src/paper_rag/retrieval/signals.py` — lexical, statement, and technique rankers.
- `src/paper_rag/retrieval/sync.py` — idempotent rebuild/sync operations.
- `src/paper_rag/retrieval/candidates.py` — parser-aware proof candidate normalization.
- `src/paper_rag/retrieval/fusion.py` — deterministic unweighted RRF.
- `src/paper_rag/retrieval/gate.py` — experimental decision rule and dev calibration sweep.
- `src/paper_rag/retrieval/service.py` — local signal/fusion/gate orchestration.
- `src/paper_rag/eval/fusion_runner.py` — resumable, atomic per-example fusion evaluation.
- `src/paper_rag/eval/compare.py` — same-dataset/split comparison renderer.
- `src/paper_rag/core/ask.py` — baseline/fusion mode and no-provider abstention path.
- `src/paper_rag/cli.py` — index, evaluation, calibration, comparison, and ask-mode commands.
- `docs/runbooks/pr2-reevaluation.md` — operator workflow requiring no source inspection.
- `tests/test_retrieval_signals.py`, `test_fusion.py`, `test_gate.py`, `test_e2e_fusion.py`,
  `test_eval_compare.py`, and `test_cli.py` — PR-2 contract and end-to-end coverage.

## Commands executed

```text
/Users/juanfers1/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest
.venv/bin/python -m pytest tests/test_db.py::test_migrate_from_empty_then_idempotent tests/test_db.py::test_migrate_pr1_database_to_pr2
.venv/bin/python -m pytest tests/test_e2e_fusion.py::test_e2e_baseline_and_fusion_runs_render_comparison tests/test_cli.py::test_cli_fusion_abstains_without_constructing_or_calling_provider
.venv/bin/python -m ruff check .
.venv/bin/python -m ruff format --check .
.venv/bin/python -m mypy
.venv/bin/paper-rag --help
.venv/bin/paper-rag index --help
.venv/bin/paper-rag eval --help
.venv/bin/paper-rag ask --help
```

## Results

- Python: 3.12.13 in a fresh virtual environment.
- Pytest: 159 passed; default suite is network-free.
- Ruff lint: passed.
- Ruff formatting: passed after formatting the final architecture-invariant test.
- Mypy: passed for 56 production source files.
- Empty DB migration 0001→0004: passed and idempotent.
- Simulated PR-1 DB upgrade 0001/0002/0003→0004: passed.
- Fixture baseline→fusion run, persisted signals/RRF/gate, comparison report: passed.
- Forced fusion abstention: persisted trace job, zero provider construction/calls: passed.
- Coverage percentage: not collected; no coverage gate is configured.
- Development DB: acceptance used isolated pytest temporary databases, not owner corpus state.
- Example report: generated and asserted by `tests/test_e2e_fusion.py`; the reproducible operator
  commands and output destinations are in `docs/runbooks/pr2-reevaluation.md`.

## Next PR recommended

```text
PR-3 — Socratic engine CLI, N1–N4 contracts, and unlock-level telemetry
```
