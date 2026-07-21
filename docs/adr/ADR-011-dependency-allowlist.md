# ADR-011 — Dependency allowlist

Status: accepted (PR-0); amended PR-5.

Runtime: `typer`, `rich`, `pydantic`, `python-dotenv`, `pyyaml`, `anthropic`, `openai`,
`chromadb`, `sentence-transformers`, `pypdf`, `langchain-text-splitters`. Dev: `pytest`,
`ruff`, `reportlab`. Anything else → escalation (§0.4.2).

PR-5 amendment (ADR-036): the thin web GUI adds runtime `fastapi`, `uvicorn[standard]`,
`jinja2`, `python-multipart` and dev `httpx` (for FastAPI `TestClient`). These are pinned
in `pyproject.toml` and exist only to drive the already-built engines from a loopback HTTP
surface; they introduce no new provider clients, no subprocess use, and no business logic.
