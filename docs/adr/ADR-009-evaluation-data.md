# ADR-009 — Evaluation data

Status: accepted (PR-0)

Golden sets are JSONL, validated on import by pydantic schemas matching spec §10 (including 10.4 hint payloads and the v0 `paper_id`/`span_hint` identifier rule). Imports, runs, per-example results and metrics are persisted in SQLite; reports render to Markdown (stdout and `reports/`).
