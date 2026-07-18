# ADR-002 — Lint, format, types

Status: accepted (PR-0)

`ruff` for linting *and* formatting (single tool, `ruff check` + `ruff format --check` in CI/tests). Type hints are mandatory on all public functions and dataclasses/models. `mypy` is deferred to PR-1 (third-party stubs for chromadb/sentence-transformers are a known time sink; recorded so it isn't relitigated).
