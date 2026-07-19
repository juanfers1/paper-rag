# Handoff 02 — PR-0 implementation complete

Milestones / commits in PR #1: `72299a9` through `580c30e`. The repository scaffold commit
`b5c96f0` was already on the base branch when PR #1 opened.

Tests and checks:

- fresh Python 3.12 clone: `pip install -e ".[dev]"` succeeded;
- `pytest`: 85 passed;
- `ruff check .`: passed;
- `ruff format --check .`: passed;
- installed `paper-rag --help`: passed;
- deterministic fixture baseline: status `ok`, hit@5 1.0, MRR 1.0, failures 0.

Spec/plan adaptations:

1. Spec §8.3 takes precedence over plan M4/ADR-006: PR-0 filters routing candidates but
   does not perform automatic fallback; evaluation is always single-model/no-fallback.
2. Evaluation provenance required by spec §11.2 was added through append-only migration
   `0002_eval_provenance.sql`; `0001_init.sql` was not rewritten.
3. Model outputs and blind-review scores use `retrieval_results.metadata_json`, avoiding a
   new out-of-scope table while retaining per-example traceability.
4. Default pricing was left unset because no verified pricing snapshot was supplied;
   unknown costs are persisted as null with a reason.

Remaining external verification:

- no live API keys or real provider calls were used (the required fake contracts pass);
- the real sentence-transformer download path is lazy and excluded from default tests;
- plan definition-of-done item 10 (first push to a remote) remains for the human owner,
  because no Git remote is configured.

Files touched this session: source, tests, migrations, config, CLI, README, operating guide,
ADRs, fixture PDFs and golden-set fixtures.

Out of bounds and not implemented: GUI, OCR, concepts/discovery, external paper search,
RRF, technique cards, ProofUnits, Lean execution/agent, MCP, auth, Postgres and deployment.
