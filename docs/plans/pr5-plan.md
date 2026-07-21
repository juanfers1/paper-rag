# PR-5 Implementation Plan — Thin web GUI, private collections, query mode

**Author:** planner (reviewer role for PR-5).
**Implementer:** **GLM 5.2 max**. Planner reviews the PR before the owner merges; same reassignment
terms as prior PRs.
**Implements:** PR-5 as scoped by the PR-0 spec §19 roadmap: `GUI delgada` (thin web GUI),
`colecciones privadas` (private-collection controls), `modo de consulta` (query-mode selection).
**Spec status:** no separate PR-5 spec; this plan is the scope authority, subordinate to the PR-0
spec for everything it already defines (§4.1 verification states, §5 schema, §6 idempotency, §7
configuration, §8.4 cost accounting, collection `visibility`), and to the delivered engines of
PR-0…PR-4 (ask/retrieval, Socratic, formalization) which this GUI only *adapts*, never reimplements.
**File destination:** `docs/plans/pr5-plan.md`, committed in F0.

---

## G. Entry gate
1. PR-4 merged (done: PR #5, merge commit `64d3d2b`; real `STATEMENT_ELABORATED` acceptance recorded).
2. Owner answers §Q (stack, private semantics under no-auth, bind address, CSRF, cost-confirm UX,
   offline assets). Owner has pre-answered Q1 (stack) and the scope (full-interactive) — see §Q.

## 1. Objective
A single-user, **loopback-only** web GUI that drives the already-built engines end to end, with a
polished, cohesive visual design:
- **Ask / retrieval** with per-query **mode selection** (`baseline` ↔ `fusion`) and **collection
  selection**, rendering the answer, cited sources, and any fusion relevance-gate abstention.
- **Socratic** tutoring (N1–N4) — start a session, request the next guarded hint, mark unblocked.
- **Formalization** — start, explicitly confirm (with optional edit, ADR-034), generate, and
  elaborate a statement; `elaborate` runs the F3 sandbox and fails closed when the toolchain or
  `lean_project_dir` is absent (unchanged from PR-4).
- **Browse + telemetry** — indexed papers, collections (visibility-enforced), existing sessions, and
  the Socratic/formalization reports.

The GUI is a **thin adapter**: it constructs the same deps the CLI builds and calls the same engine
functions. It contains **no** business logic, **no** direct provider clients, and **no** subprocess
use. Every generation still flows through `policy/` + `providers/`; Lean still runs only inside
`formalization/sandbox.py`. `STATEMENT_ELABORATED` remains distinct from a verified proof.

Explicitly OUT (backlog / later PRs): authentication, multi-user, remote/LAN deployment, Postgres,
MCP, concept/discovery graph and arXiv/Semantic Scholar surfaces (§19 PR-1.5, PR-6), and any change
to engine semantics. The GUI must not become a second implementation of any engine.

## 2. New ADRs (GLM copies to `docs/adr/` in F0; numbering continues at ADR-036)

**ADR-036 — Thin web GUI: FastAPI, loopback-only, single-user, no auth.** The GUI is a FastAPI +
Jinja2 server-rendered app launched by `paper-rag gui`, bound to `127.0.0.1` only. Per spec §PR-0
constraints (no auth, no multi-user, no remote), there is no login and no account model; the GUI
trusts the local operator. Chosen over Streamlit because PR-5 needs mandatory confirm/cost UX,
deterministic server-rendered responses, and unit-testability (FastAPI `TestClient`) that Streamlit
does not cleanly provide; chosen over stdlib `http.server` for routing/validation ergonomics at
acceptable, pinned dependency cost. Front-end interactivity uses **HTMX**, vendored locally under
`static/` (no runtime CDN — the tool stays offline/local-first). No SPA, no build step.

**ADR-037 — Private-collection visibility enforcement.** `CollectionConfig.visibility`
(`private|project|public`) is defined in config (spec §7) but is not enforced anywhere today. The GUI
introduces a single reusable gate: `private` collections are **excluded from default listings and
pickers** and are queryable only after an **explicit opt-in selection**; `project`/`public` are
listed within the active project. Under single-user/no-auth this is *surface control*, not
per-identity authorization — documented as such. The gate is a pure function reused by every route
(and adoptable by the CLI later), never re-derived per template.

**ADR-038 — Query-mode selection is a per-request override, validated server-side.** The Ask surface
lets the operator pick `baseline` or `fusion` and a collection per request, defaulting to
`config.retrieval.mode` and the configured collection. `fusion` requires `FusionDeps`; when
unavailable the GUI renders a clear message instead of failing. The chosen mode and collection are
recorded in the existing `ask` job metadata (`retrieval_mode`) for traceability — no new job type.

**ADR-039 — No cost or side effects on GET; state-changing actions are explicit, cost-previewed
POSTs.** Every `GET` is a pure, side-effect-free read. Anything that spends provider budget or
mutates state (ask generation, Socratic hint, formalization step/elaboration) is a `POST` behind an
explicit two-step **preview → confirm** flow that shows the model chain and
`engine.estimate_request_cost` estimate first. This mirrors the fail-closed confirm posture of
ADR-034 (whose mandatory interpretation confirmation the GUI preserves) and keeps existing cost caps
(ADR-035, budgets) authoritative.

**ADR-040 — GUI is a thin adapter; enforced by architecture invariants.** The `gui` package must not
import provider SDK clients, must not `import subprocess` or call `os.system/exec*`, must not emit a
`PROOF_*` status, and must not `print` (uses `logging`). These mirror the Socratic/formalization
invariants and the F7 untrusted-execution confinement, extended to include `gui/`. Generation and
Lean execution happen only in their existing homes.

## 3. Repository layout (deltas only)
```text
src/paper_rag/gui/
  __init__.py            # create_app, GuiDeps, run_server; public surface
  app.py                 # FastAPI factory: routes, template env, static mount
  deps.py                # GuiDeps dataclass + builders (mirror cli.py wiring)
  access.py              # ADR-037 visibility gate (pure)
  actions.py             # preview/confirm helpers (ADR-039 cost preview)
  views/                 # request handlers grouped by surface (ask, socratic, formalize, browse)
  templates/             # Jinja2: base.html + per-surface templates
  static/                # design-system CSS + vendored htmx.min.js (offline)
src/paper_rag/config/schema.py   # + GuiConfig (host, port, surfaces, csrf)
src/paper_rag/cli.py             # + `paper-rag gui` command (launch uvicorn)
docs/adr/ADR-036..040-*.md
docs/runbooks/pr5-web-gui.md
docs/delivery/pr5-delivery.md
docs/handoffs/08-implementer-pr5-complete.md
tests/test_gui_*.py, tests/test_access.py
pyproject.toml           # + fastapi, uvicorn[standard], jinja2, python-multipart (httpx dev)
```

## 4. Interfaces (frozen for PR-5 — changes require escalation)
```python
# config/schema.py
class GuiConfig(BaseModel):
    host: str = "127.0.0.1"          # loopback only; LAN bind is out of scope (ADR-036)
    port: int = Field(default=8787, gt=0, lt=65536)
    enable_socratic: bool = True
    enable_formalize: bool = True
    csrf_required: bool = True

# gui/deps.py
@dataclass(frozen=True)
class GuiDeps:
    config: AppConfig; engine: PolicyEngine
    provider_factory: Callable[[], ProviderRegistry]
    database: Database; store: VectorStore; jobs: JobsRepo; collections: CollectionsRepo
    proof_units: ProofUnitsRepo; technique_cards: TechniqueCardsRepo
    statements_index: EmbeddingIndex; cards_index: EmbeddingIndex; lexical_index: ChunkFtsIndex
    sessions: FormalizationSessionsRepo; socratic: SocraticSessionsRepo; turns: SocraticTurnsRepo
    compiler_runs: CompilerRunsRepo
    project_id: str
    # Mirrors cli.py's _fusion_deps/_socratic_deps/_formalization_deps/_lean_compiler wiring
    # exactly (same repos/indexes, same constructor shapes) rather than re-deriving it; a
    # GuiDeps field list that drifts from Runtime's is the one thing to keep in lockstep.
    def ask_deps(self, *, collection, mode) -> AskDeps            # builds FusionDeps when mode==fusion
    def socratic_deps(self, *, collection) -> SocraticDeps
    def formalization_deps(self, *, collection) -> FormalizationDeps
    def lean_compiler(self) -> LeanCompiler                       # SubprocessLeanCompiler or refuse

# gui/access.py  (ADR-037)
def visible_collections(config: AppConfig, repo: CollectionsRepo, *,
                         include_private: bool = False) -> list[str]
def assert_collection_accessible(name: str, *, config: AppConfig, repo: CollectionsRepo,
                                  allow_private: bool) -> None
    # Two independent checks, both required: (a) existence via repo.get_by_name(name) is not
    # None — the same DB check cli.py's _collection_id (cli.py:329-334) makes, so an unknown
    # name 404s exactly like the CLI's ConfigError; (b) visibility via
    # config.collections[name].visibility (ADR-037 gate) — private requires allow_private=True.
    # Neither check substitutes for the other.

# gui/actions.py  (ADR-039)
class CostPreview(BaseModel): model_chain: list[str]; estimate_usd: float | None; will_run: str
def preview_generation(task: str, request: GenerationRequest, *, deps: GuiDeps, collection) -> CostPreview
    # estimate_usd = sum(engine.estimate_request_cost(m, request) for m in chain); any model in
    # the chain lacking pricing makes the whole estimate None (unknown), never a partial number.
    # PolicyEngine.decide() returns a single-element chain today (spec §8.3 defers real fallback
    # to a later phase — see policy/engine.py's `selected = [allowed[0]]`), so this sums to
    # exactly chain[0]'s estimate right now; the sum-over-chain shape is what stays correct
    # without a rewrite once fallback ships.

# gui/app.py
def create_app(deps: GuiDeps) -> FastAPI            # pure factory; no network/db side effects at import
def run_server(config: AppConfig, *, env: Mapping[str, str]) -> None   # builds deps, launches uvicorn

# cli.py
@app.command("gui")
def gui(ctx: typer.Context, host: str | None = None, port: int | None = None) -> None
```
Route table (server-rendered; GET = pure read, POST = confirmed action per ADR-039):
```text
GET  /                overview: counts, recent sessions, telemetry summary
GET  /papers          store.list_papers()
GET  /collections     visible_collections(); private revealed only via explicit ?include_private
GET  /ask             form: mode + collection pickers
POST /ask             preview→confirm→ask(); renders Answer | AbstentionAnswer + sources
GET  /socratic        list sessions
POST /socratic/start | /socratic/{id}/hint | /socratic/{id}/unblock ; GET /socratic/{id}
GET  /formalize       list sessions
POST /formalize/start | /{id}/confirm | /{id}/generate | /{id}/elaborate ; GET /formalize/{id}
GET  /telemetry       render_formalization_report() + socratic report
GET  /healthz         liveness; GET /static/*
```
Invariants: `gui/` imports no provider client and no `subprocess` (ADR-040, arch tests); no route
handler reaches a `PROOF_*` status; GET handlers call only read/list/repo functions (no
`generate_with_policy`, no engine step, no `compiler.compile`); the mandatory ADR-034 interpretation
confirmation and all PR-0…PR-4 guards remain byte-identical (frozen).

## 5. Milestones (strict order; each ends green: pytest + ruff + mypy, committed)
- **F0 — Gate + scaffolding.** Commit this plan; ADR-036..040; add pinned deps; `gui/` skeleton with
  `create_app`, `GuiConfig`, `GuiDeps`, base template + design-system CSS + vendored htmx; `GET
  /healthz`; `paper-rag gui` command; first architecture-invariant test for `gui/` (no provider/
  subprocess import). `TestClient` smoke test.
- **F1 — Read-only browse.** `/`, `/papers`, `/collections` (naïve list), `/telemetry` — all pure
  GET over existing repos/renderers. No cost, no writes. `TestClient` tests.
- **F2 — Private-collection controls (ADR-037).** `access.py` gate + tests; apply to `/collections`
  and to every collection picker; `assert_collection_accessible` on query paths; document the
  no-auth caveat.
- **F3 — Ask + query-mode selection (ADR-038, ADR-039).** Ask form (mode + collection), preview→
  confirm→`ask()`; render answer, sources, fusion abstention. Deterministic tests with a fake
  provider (reuse the existing `QueueProvider`-style fake); assert cost preview and metadata.
- **F4 — Interactive Socratic.** `start_session` / `request_hint` (N1→N4, guard preserved) /
  `mark_unblocked`; session view lists guarded turns. Confirm/cost UX. Fake-provider tests including
  a guard-violation render.
- **F5 — Interactive formalization.** `start_formalization` / `confirm_interpretation` (+edit,
  mandatory ADR-034) / `generate_statement` / `elaborate_statement` via `lean_compiler()`; renders
  each state and FAILED reasons. Elaborate fails closed when `lean_project_dir` unset (asserted).
  Tests with fake provider + `FakeLeanCompiler`.
- **F6 — Visual polish (“prettiest”).** Cohesive design system: type scale, spacing, color tokens,
  cards, empty/error/loading states, cost + latency display, responsive layout, keyboard-friendly
  forms, HTMX progressive enhancement with no-JS fallback. Overview dashboard finalized.
- **F7 — Hardening + delivery.** Extend arch invariants (add `gui/` to the untrusted-execution AST
  test; add a “no generation on GET” test); CSRF token on POST forms + same-origin check
  (`csrf_required`); security note (loopback-only, no auth, untrusted-input, cost caps); runbook,
  delivery note, planner handoff.

## 6. Q. Open parameters — all locked; ready for F1
- **Q1 (stack):** FastAPI + Jinja2 + HTMX, loopback-only; Streamlit/stdlib rejected (ADR-036).
  Scope: **full-interactive** (ask + Socratic + formalize). **Locked.**
- **Q2 (private semantics under no-auth):** opt-in only — `private` excluded from default
  listings/pickers, queryable only via explicit opt-in; not per-identity auth. **Locked.**
- **Q3 (bind + port):** `127.0.0.1:8787`; LAN binding out of scope. **Locked.**
- **Q4 (CSRF):** on — per-process token embedded in POST forms + same-origin check
  (`csrf_required: true`); a loopback port is still reachable by other local processes/pages.
  **Locked.**
- **Q5 (cost-confirm UX):** two-step preview (`estimate_request_cost`) then explicit confirm
  before any provider call or elaboration (ADR-039), mirroring ADR-034's posture. **Locked.**
- **Q6 (offline assets):** vendor htmx + CSS locally under `static/`, no runtime CDN. **Locked.**

## 6a. Gap resolutions folded into F0 (implementer-level, no owner escalation)
1. `GuiDeps` carries the fusion/socratic/formalization repos and indexes verbatim (see §4) —
   `database`, `statements_index`, `cards_index`, `lexical_index` (`ChunkFtsIndex`),
   `technique_cards` — built exactly as `Runtime` builds them in `cli.py:209-237`, passed once
   at server start. No new engine wiring, no semantics change.
2. `CostPreview.estimate_usd` sums `estimate_request_cost` over the full routed chain, `None` if
   any model in it lacks pricing (§4); today's chain is always length 1 (`policy/engine.py`'s
   `selected = [allowed[0]]`), so this is presently identical to a single-model estimate but
   needs no rewrite if multi-model fallback ships later.
3. `assert_collection_accessible` splits into an existence check (`repo.get_by_name`, mirroring
   `cli.py:329-334`'s `_collection_id`) and a visibility check (`config.collections[name]`) — an
   unknown collection 404s exactly like the CLI's `ConfigError`, independent of visibility.

## 7. Pattern note for later PRs
PR-6 (proof generation → `PROOF_VERIFIED`, repair, axiom audit, Lean→math explanation) extends the
engines, not this GUI; the GUI’s thin-adapter shape (`GuiDeps` + `create_app` + per-surface views +
the ADR-037/039 gates) is the template for surfacing PR-6 once it lands. ADR numbering for PR-6
starts at ADR-041.
