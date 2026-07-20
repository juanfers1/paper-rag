# Backlog — out-of-scope ideas parked through PR-3

Per plan §0.5: anything not in spec §3 scope or plan §5 milestones lands here instead of in code.

- Final technique taxonomy replacing `open-v0`.
- Per-signal weights, learned fusion, and the definitive calibrated relevance gate.
- Concept/discovery extraction and gap/analogy discovery.
- arXiv and Semantic Scholar ingestion/search.
- Lean execution, repair agents, and verified-artifact production.
- GUI, MCP surface, authentication, Postgres, and remote deployment.
- OCR for PDFs without an extractable text layer.
- ProofUnit segmentation span relaxer / few-shot prompt tuning for non-Claude models (handling identical statement/proof spans).
- Interactive Socratic REPL mode; PR-3 intentionally exposes auditable one-command-per-turn flow.
- Configurable guard retry policy with explicit attempt/cost display; never a silent retry loop.
- Optional LLM hint judge, only after calibration against the existing model-blind human rubric.
- Learned hint-level escalation from sufficient unlock telemetry, preserving strict +1 as the safe default.
- Index or dedicated column for session-job lookup; `_load_frozen_context` and `_session_job_ids` currently scan all `proof_guidance` jobs, which is acceptable only at v0 scale.
