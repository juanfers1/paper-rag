# PR-5 Delivery Note

## Scope

PR-5 delivers the thin web GUI (`GUI delgada`), private-collection controls
(`colecciones privadas`), and query-mode selection (`modo de consulta`) per the PR-0
spec §19 roadmap. The GUI is a **thin adapter** over the already-built PR-0…PR-4 engines;
it contains no business logic, no provider clients, and no subprocess use (ADR-040).

## Branch

`pr-5`, based on merged PR-4 commit `8b68d1f`.

## Milestone commits

- `cc71312` — F0 plan, ADR-036..040, pinned deps, gui/ skeleton, GuiConfig/GuiDeps, healthz,
  arch-invariant tests, TestClient smoke;
- F1 — read-only browse routes (/, /papers, /collections, /telemetry);
- F2 — private-collection visibility controls (ADR-037 gate + ?include_private);
- F3 — Ask surface with query-mode selection + two-step cost preview (ADR-038, ADR-039);
- F4 — interactive Socratic (start/hint/unblock, guard-violation render);
- F5 — interactive formalization (start/confirm/generate/elaborate, fail-closed);
- F6 — visual polish (design system, responsive, HTMX progressive enhancement);
- F7 — hardening (CSRF, no-generation-on-GET AST test, runbook, delivery, handoff).

## New ADRs

- **ADR-036**: FastAPI, loopback-only, single-user, no auth; HTMX 2.0.9 vendored offline.
- **ADR-037**: Private-collection visibility gate (surface control, not per-identity auth).
- **ADR-038**: Query-mode selection is a per-request override, validated server-side.
- **ADR-039**: No cost or side effects on GET; state-changing actions are explicit,
  cost-previewed POSTs (chain-summed estimate; None propagates per spec §8.4).
- **ADR-040**: GUI is a thin adapter; enforced by architecture invariants (no provider
  imports, no subprocess, no PROOF_* status, no generation on GET).

## Changed files

- `pyproject.toml`: + fastapi, uvicorn[standard], jinja2, python-multipart (runtime);
  + httpx (dev, for TestClient).
- `src/paper_rag/config/schema.py`: + `GuiConfig` (host, port, surfaces, csrf).
- `src/paper_rag/config/__init__.py`: + `GuiConfig` export.
- `src/paper_rag/db/database.py`: + `check_same_thread` parameter (GUI uses False for
  FastAPI worker-thread compatibility with WAL mode).
- `src/paper_rag/cli.py`: + `paper-rag gui` command (loopback-only, lazy import,
  client_factory injected so gui/ never imports the provider-construction helper).
- `src/paper_rag/core/ask.py`: + `retrieval_mode: "baseline"` to the baseline path's
  request metadata for ADR-038 traceability parity with the fusion path.
- `src/paper_rag/gui/`: new package — `__init__.py`, `app.py` (create_app, run_server,
  CsrfMiddleware), `deps.py` (GuiDeps), `access.py` (ADR-037 gate), `actions.py`
  (CostPreview), `views/` (browse, ask, socratic, formalize), `templates/` (12 Jinja2
  templates), `static/` (design-system CSS + vendored htmx.min.js).
- `tests/test_architecture_invariants.py`: + gui/ provider-ban, PROOF_*-ban,
  subprocess-ban (untrusted-execution AST test now covers gui/), no-generation-on-GET
  AST test.
- `tests/test_access.py`: 12 unit tests for the ADR-037 gate.
- `tests/test_gui_app.py`: 36 TestClient tests covering all surfaces + CSRF + no-JS fallback.
- `tests/test_e2e_core.py`: updated baseline metadata assertion (retrieval_mode).

## Deterministic acceptance

Verified in `/Users/juanfers1/paper-rag` on Python 3.12.13:

- pytest: 349 passed, 1 skipped; default suite network-free;
- `ruff check .`: passed;
- `ruff format --check .`: passed for 116 files;
- `mypy`: no issues found in 80 source files.

## Known limitations

- **No auth, no multi-user**: the GUI trusts the local operator (ADR-036). Private
  collections are surface control, not per-identity authorization (ADR-037).
- **Loopback only**: LAN/remote deployment is out of scope; the CLI refuses non-loopback
  hosts.
- **Per-process CSRF token**: rotates on each GUI restart. Acceptable for a single-user
  loopback tool; not suitable for multi-user without session-based tokens.
- **HTMX progressive enhancement**: forms work without JS; HTMX adds loading indicators
  and `hx-boost` navigation. No SPA, no build step.
- **No real Lean acceptance in GUI tests**: F5 uses `FakeLeanCompiler`; real Lean
  acceptance is unchanged from PR-4 (runbook `docs/runbooks/pr4-statement-formalization.md`).

## Next-PR recommendation

PR-6 (proof generation → `PROOF_VERIFIED`, repair, axiom audit, Lean→math explanation)
extends the engines, not this GUI. The GUI's thin-adapter shape (`GuiDeps` + `create_app`
+ per-surface views + the ADR-037/039 gates) is the template for surfacing PR-6 once it
lands. ADR numbering for PR-6 starts at ADR-041.
