# Handoff 08 — PR-5 implementation complete

Branch: `pr-5`, based on merged PR-4 commit `8b68d1f`.

GitHub: project PR-5 is GitHub pull request (to be opened by the owner).

## Milestone commits

- `cc71312` — F0 plan, ADR-036..040, pinned deps, gui/ skeleton, GuiConfig/GuiDeps,
  healthz, arch-invariant tests, TestClient smoke;
- F1 — read-only browse routes (/, /papers, /collections, /telemetry);
- F2 — private-collection visibility controls (ADR-037 gate + ?include_private);
- F3 — Ask surface with query-mode selection + two-step cost preview (ADR-038, ADR-039);
- F4 — interactive Socratic (start/hint/unblock, guard-violation render);
- F5 — interactive formalization (start/confirm/generate/elaborate, fail-closed);
- F6 — visual polish (design system, responsive, HTMX progressive enhancement);
- F7 — hardening (CSRF, no-generation-on-GET AST test, runbook, delivery, handoff).

The detailed changed-file summary, commands, deterministic results, limitations, and
next-PR recommendation are in [`docs/delivery/pr5-delivery.md`](../delivery/pr5-delivery.md).
The complete operator workflow is in
[`docs/runbooks/pr5-web-gui.md`](../runbooks/pr5-web-gui.md).

## Deterministic acceptance

Verified in `/Users/juanfers1/paper-rag` on Python 3.12.13:

- pytest: 349 passed, 1 skipped; default suite network-free;
- `ruff check .`: passed;
- `ruff format --check .`: passed for 116 files;
- `mypy`: no issues found in 80 source files.

## Plan deviations (all implementer-level, no owner escalation)

1. **`GuiDeps` dataclass expanded** beyond the plan's frozen signature to include
   `database`, `statements_index`, `cards_index` — `_fusion_deps` needs them to build
   `FusionDeps` mirroring `cli.py:421`. No engine semantics change.
2. **`provider_factory` signature** is `Callable[[str, AppConfig], ProviderRegistry]`
   (takes `prompt_version` + `config`), not `Callable[[], ProviderRegistry]` — needed to
   satisfy the CLI's `runtime.registry(prompt_version=..., config=...)` seam for
   per-session config overrides (e.g. raised Socratic cost cap).
3. **`client_factory` seam** added to `run_server` — `gui/` never imports
   `build_provider_clients` (ADR-040). The CLI builds provider clients and injects them.
4. **`CostPreview.estimate_usd`** is the chain sum (primary + fallback that would run);
   `None` propagates if any model lacks pricing. Documented in ADR-039.
5. **`assert_collection_accessible`** takes `repo` parameter for DB existence check,
   separate from config visibility. `visible_collections` is config-only (ensure_bootstrap
   guarantees DB rows exist for every configured collection).
6. **CSRF middleware** is a pure ASGI middleware (not `BaseHTTPMiddleware`) to preserve
   the request body for `Form(...)` parameter extraction after the middleware reads the
   form for token validation.
7. **`lean_compiler()` placeholder** in the elaborate route: when `lean_project_dir` is
   unset, a `_PlaceholderCompiler` is passed to `elaborate_statement` so the fail-closed
   path inside the engine (which sets `LeanProjectNotConfigured`) is reached, preserving
   PR-4 behavior byte-identical.
8. **`env` parameter on `run_server`/`_build_deps`** (planner review fix): the GUI
   registry now receives `secret_values` computed from `env` exactly as the CLI does
   (`env.get(config.api_key_env_for(name), "")` for each provider), restoring API-key
   redaction parity. The original `secret_values=[]` dropped redaction; this fix threads
   the env through the `client_factory` seam without `gui/` importing the
   provider-construction helper.

## Frozen PR-0…PR-4 guards (byte-identical, untouched)

- ADR-034 mandatory interpretation confirmation
- Socratic N1–N4 guard (ADR-026)
- Sandbox fail-closed on missing toolchain (ADR-030/033)
- Cost caps (ADR-035, per-job/per-request/per-session budgets)
- `STATEMENT_ELABORATED` ≠ verified proof (spec §4.1)

Ready for planner review.
