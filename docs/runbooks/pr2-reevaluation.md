# PR-2 runbook — rebuild, re-evaluate, calibrate, and compare

PR-2 adds three local retrieval signals, unweighted RRF, and an **experimental** relevance gate.
Retrieval and evaluation make no provider calls. Only an accepted `ask` request may call a model;
when the gate abstains, `ask` records the decision and skips provider construction and transport.

The shipped evidence-first defaults are:

- RRF `k: 60`;
- gate display metric: balanced accuracy on the dev split;
- `retrieval.mode: baseline` until the real-corpus comparison supports switching;
- gate observe mode: `min_fused_score: 0.0`, `min_signals: 1`, `enabled: true`.

## 1. Prepare the PR-1 state

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
paper-rag db migrate
paper-rag config validate
paper-rag add-pdfs-dir data/raw_pdfs
```

PR-2 consumes validated ProofUnits and technique cards. Complete the PR-1 review/card loop first
if the corpus does not have them:

```bash
paper-rag segment run
paper-rag segment export-review --output data/golden/segment-review.jsonl
# fill reviewer and verdict fields
paper-rag segment import-review data/golden/segment-review.jsonl
paper-rag cards extract
```

> **Upgrade warning:** Segmentation requests now set `max_tokens: 4096`. Generation parameters
> participate in the job idempotency key, so the first `paper-rag segment run` after upgrading
> re-processes already-segmented papers and makes one fresh provider call per paper. The new results
> supersede prior units rather than duplicating them when boundaries repeat, because those units
> retain the same deterministic IDs. Subsequent runs with unchanged parameters resume normally.

## 2. Build all three derived indexes

```bash
paper-rag index rebuild-lexical
paper-rag index sync-statements
paper-rag index sync-techniques
```

The lexical index is also fed whenever `add-pdf` adds new chunks. `rebuild-lexical` backfills from
canonical Chroma state. Statement and technique indexes are derived from canonical SQLite rows;
rejected ProofUnits and deleted cards leave their derived indexes on the next sync. Repeating all
three commands without source changes reports zero additions, updates, and removals.

Run the relevant command again after adding PDFs, reviewing ProofUnits, editing statements, or
extracting/deleting cards.

## 3. Import the golden dataset and run both retrieval modes

Use `analogies-v1` when the ProofUnit migration/review is complete. PR-2 still supports v0.

```bash
paper-rag eval import data/golden/analogies-v1.jsonl
paper-rag eval run analogies-v1 --task retrieval-baseline --split dev
paper-rag eval run analogies-v1 --task retrieval-fusion --split dev
```

Both commands print a run ID. Repeating an interrupted command with the same dataset, split,
config, and prompt version resumes its running row and skips examples already persisted. A single
failing example is recorded without stopping the rest of the run.

## 4. Inspect and compare persisted evidence

```bash
paper-rag eval report BASELINE_RUN --output reports/baseline.md
paper-rag eval report FUSION_RUN --output reports/fusion.md
paper-rag eval compare BASELINE_RUN FUSION_RUN --output reports/comparison.md
```

`eval compare` refuses different datasets or splits. Its columns show hit@5, MRR, correct
abstentions, false matches on `no_match`, per-signal contribution, latency, gate settings, config
hash, Git commit, prompt version, and parser version. A fusion report is always labeled
**EXPERIMENTAL**; an observe-mode result is labeled so zero abstentions cannot be mistaken for a
calibrated operating point.

## 5. Sweep the experimental gate on the dev run

```bash
paper-rag eval calibrate-gate FUSION_RUN --output reports/gate-curve.md
```

The command evaluates `min_signals ∈ {1,2,3}` against deciles of observed top fused scores. Every
row reports no-match detection, answerable retention, and their balanced accuracy. It never edits
`config.yaml`. The owner must choose thresholds manually, update `retrieval.gate`, and create a new
fusion run whose new config hash preserves the comparison boundary.

> No presentar la abstención como métrica calibrada definitiva en esta fase.

## 6. Exercise `ask` without changing the default prematurely

The shipped default remains baseline:

```bash
paper-rag ask "How does the Yoneda lemma use a universal property?"
```

Exercise fusion explicitly after syncing indexes:

```bash
paper-rag ask "How does the Yoneda lemma use a universal property?" --mode fusion
```

An accepted gate decision calls the configured `ask` provider and prints the persisted record ID.
An abstention prints the gate reason and a job ID with `provider_call=skipped`; the job metadata
contains the decision and retrieval candidate IDs, while `provider_calls` receives no row.

Only change `retrieval.mode` to `fusion` after real-corpus fusion is at least as good as baseline
on hit@5 and MRR without an abstention regression.

## 7. Verify the checkout

```bash
pytest
ruff check .
ruff format --check .
mypy
paper-rag index --help
paper-rag eval --help
paper-rag ask --help
```
