# ADR-013 — Segmentation pipeline shape

Status: accepted (PR-1)

Segmentation is one policy-authorized LLM job per paper using task `segmentation`, prompt
`seg_v1`, parser/config/model/parameter-aware idempotency, and structured-output-capable models.
The response is parsed as JSON and validated before any ProofUnit is stored. Malformed output
fails that paper's job while the batch continues.

A succeeded job with a persisted-segmentation checkpoint is skipped on resume. Budget exhaustion
uses the task's `on_exhaustion` rule and pauses the batch. No provider client is called directly.
