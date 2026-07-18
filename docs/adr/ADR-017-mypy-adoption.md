# ADR-017 — mypy adoption

Status: accepted (PR-1; revisits ADR-002 without editing it)

Mypy joins pytest and Ruff as a required gate. Production code under `src/paper_rag` uses
`disallow_untyped_defs` and `no_implicit_optional`; tests are excluded for PR-1. Missing type
information from Chroma, sentence-transformers, and LangChain text splitters is ignored at the
module boundary.
