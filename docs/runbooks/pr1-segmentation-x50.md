# PR-1 runbook — reach 50 validated ProofUnits

This procedure is resumable at every model-calling step. Use the same config, prompt version,
parser version, and PDFs when resuming; changing any identity input intentionally creates new jobs.

## 1. Prepare the corpus

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
paper-rag db migrate
paper-rag config validate
paper-rag providers validate
paper-rag add-pdfs-dir data/raw_pdfs
```

The default `segmentation` chain is Claude Sonnet 5 followed by Claude Fable 5 in config. PR-1
still performs one authorized call and does not add automatic fallback, as required by the PR-0
spec. Both configured candidates must advertise structured output.

## 2. Propose ProofUnits

```bash
paper-rag segment run
paper-rag segment status
```

`segment run` checkpoints one job per paper. If the process is interrupted, run the identical
command again: papers with completed persisted segmentation are skipped without provider calls.
A budget-limited run reports `paused`; increase or replenish the approved budget, then rerun.

To process selected papers only:

```bash
paper-rag segment run PAPER_ID_1 PAPER_ID_2
```

## 3. Perform model-blind human review

```bash
paper-rag segment export-review --output data/golden/segment-review.jsonl
```

The export contains no model/provider identity. For every line, set a non-empty `reviewer` and
one verdict:

- `valid`: accept the proposed statement/proof boundaries;
- `invalid`: reject the unit;
- `fix`: provide both `corrected_statement_span` and `corrected_proof_span` as `[start, end]`.

Then import the decisions:

```bash
paper-rag segment import-review data/golden/segment-review.jsonl --threshold 0.8
paper-rag segment status
```

The import creates a `segmentation-validation` evaluation run. If precision is below 0.80, inspect
the evaluation report and iterate the segmentation prompt before scaling the remaining corpus.

## 4. Repeat until validated ≥ 50

`segment status` prints total proposed, validated, and rejected units. Add more PDFs or run the
remaining paper IDs, export only newly proposed units, and import another review batch. Stop only
when `validated` is at least 50 and the latest review precision meets the threshold.

No source inspection is needed; the loop is:

```text
add PDFs → segment run → export-review → human decisions → import-review → segment status
```

## 5. Extract cards and migrate the golden set

```bash
paper-rag cards extract
paper-rag golden migrate data/golden/analogies-v0.jsonl \
  --output data/golden/analogies-v1.jsonl
paper-rag eval import data/golden/analogies-v1.jsonl
paper-rag eval run analogies-v1 --task retrieval-baseline
```

Card extraction refuses non-validated units and is resumable per unit. Budget exhaustion pauses
the batch before a provider call. Review `needs-annotation.jsonl` after golden migration; every row
requires a human mapping before it can become proof-level ground truth.

## 6. Verify the checkout

```bash
pytest
ruff check .
ruff format --check .
mypy
```
