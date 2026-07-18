# ADR-010 — Logging and errors

Status: accepted (PR-0)

Stdlib `logging` with a module-level logger per file; no `print` in library code (CLI output goes through rich console). Exceptions: a small hierarchy (`PaperRagError` → `ConfigError`, `ProviderError`, `PolicyError`, `IngestError`, `EvalError`). Library code raises; only the CLI layer catches-and-renders.
