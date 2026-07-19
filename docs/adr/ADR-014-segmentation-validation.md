# ADR-014 — Segmentation validation protocol

Status: accepted (PR-1)

Proposed units are exported to model-blind JSONL with statement/proof text and offsets. A human
imports `valid`, `invalid`, or `fix` verdicts; corrected offsets are required for `fix`. Reviewer
and UTC timestamp are retained in metadata.

Each import records a `segmentation-validation` evaluation run. Precision is validated/reviewed,
with 0.80 selected from the plan's recommended default acceptance threshold. The ×50 target is operational:
the runbook drives the same resumable pipeline until at least 50 units are validated.
