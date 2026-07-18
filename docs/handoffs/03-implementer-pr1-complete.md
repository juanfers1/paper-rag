# Handoff 03 — PR-1 implementation complete

Branch: `pr-1`, based on merged PR-0 commit `9373504`.

Milestone commits:

- `5ad9338` — all seven PR-0 review follow-ups;
- `a97c10b` — N0 schema, repositories, ADRs, config, CI, and mypy;
- `0548e9f` — N1 one-paper ProofUnit segmentation;
- `340f995` — N2 resumable segmentation batches;
- `5c301cb` — N3 model-blind validation loop and precision metric;
- `df65deb` — N4 technique cards with budget pause;
- `adbafa3` — N5 analogies-v1 migration and proof-level hit rule;
- `ef7ffd2` — N6 CLI and ×50 runbook;
- this handoff commit — N7 hardening and delivery note.

## Acceptance verification

Verified from a fresh Python 3.12.13 virtual environment after
`pip install -e ".[dev]"`:

- pytest: 108 passed, default network-free suite;
- `ruff check .`: passed;
- `ruff format --check .`: passed (65 files);
- `mypy`: passed (47 production source files);
- installed `paper-rag --help`: passed;
- installed `segment`, `cards`, and `golden` command-group help: passed;
- empty DB migration: 0001 → 0002 → 0003 passed;
- simulated PR-0 DB upgrade: 0001/0002 → 0003 passed.

## Delivered behavior

1. ProofUnits use deterministic boundary/parser identities, retain source-document and job
   provenance, and remain proposed until a human verdict.
2. Segmentation is one policy-routed checkpoint per paper. Malformed responses fail only that
   paper; an interrupted batch skips succeeded papers without repeated provider calls.
3. Review JSONL is model-blind. Valid/invalid/fix decisions retain reviewer and timestamp, and
   segmentation precision is a normal evaluation run with a default threshold of 0.80.
4. Technique-card extraction refuses non-validated units, validates evidence quotes, is
   taxonomy-aware (`open-v0`), resumes per unit, and exercises `on_exhaustion: pause`.
5. Golden migration maps only checkable v0 span hints to validated proof IDs, writes unresolved
   positives to `needs-annotation.jsonl`, preserves v0 import, and selects v0/v1 hit rules by
   dataset schema.
6. CI now gates pytest, Ruff lint/format, and mypy. The CLI exposes the complete PR-1 workflow,
   with an operator runbook for reaching at least 50 validated units.
7. All seven non-blocking PR-0 review findings have regression coverage.

## Plan/spec adaptations

1. The plan named `0002_proof_units.sql`, but merged PR-0 already published
   `0002_eval_provenance.sql`. The append-only schema rule therefore requires
   `0003_proof_units.sql`; no published migration was edited.
2. The owner's instruction to proceed used the plan recommendations for the two open parameters:
   segmentation precision threshold 0.80 and Sonnet 5 → Fable 5 configured model order.
3. The configured second segmentation model is retained for future routing, but PR-1 does not add
   automatic provider fallback because the authoritative PR-0 spec reserves it for T1b.
4. No live provider/API calls or embedding-model download were needed for acceptance. The full
   sentence-transformers dependency path installs successfully; default tests use injected fake
   transports and deterministic embeddings.
5. The operational ×50 outcome depends on the owner's corpus and human review. Tests demonstrate
   the exact machinery with three proposed, reviewed, and validated fixture units; the runbook
   repeats that resumable loop until `validated >= 50`.

## Scope audit

Not implemented: final taxonomy, three-retrieval fusion/RRF, relevance gate, concepts/discovery,
external paper search, Lean execution or agents, GUI, MCP, authentication, Postgres, or deployment.
Those items remain parked in `docs/backlog.md`. The PR-0 verification guard is unchanged.
