# PR-0 Implementation Plan
**Author:** Claude Fable 5 (planner role)
**Implements:** `docs/specs/pr0.md` (spec v2, greenfield) — the spec is the contract; this plan is how we execute it.
**Audience:** the implementing agent ("Implementer", planned: GPT-5.6 Sol), the debugging agent ("Debugger", planned: Kimi K3), and the human owner.
**Language note:** written in English deliberately — cross-agent artifacts stay in English; user-facing docs may be in Spanish.
---
## 0. Agent protocol — read this first
### 0.1 Roles and ownership
| Role | Owns | May edit | Must NOT edit |
|---|---|---|---|
| **Planner** (Fable 5) | This plan, ADRs, interfaces (§4) | Plan, ADRs via new ADR | Implementation code |
| **Implementer** (Sol) | Implementation of milestones §5, in order | Source, tests, docs listed per milestone | ADRs, interfaces in §4, the spec, applied migrations |
| **Debugger** (K3) | Making failing tests pass | Function bodies, test fixtures, bug fixes | ADRs, interfaces in §4, the spec, applied migrations, test *assertions* that encode spec behavior |
| **Human owner** | Final review, merges, API keys, golden sets | Everything | — |
### 0.2 Precedence and conflict rule
`spec (docs/specs/pr0.md)` > `this plan` > `code comments` > `agent judgment`.
If the spec and this plan conflict, or either is ambiguous in a way that forces a design choice: **stop and escalate** (template §8.3). Do not improvise architecture. Small implementation choices inside a defined interface (variable names, private helpers, loop vs comprehension) are agent judgment — proceed without asking.
### 0.3 Handoffs are artifacts, not conversation
No agent should rely on another agent's chat history or reasoning traces surviving a handoff. Every handoff produces a file in `docs/handoffs/` using the templates in §8. Tests are the shared source of truth: a claim without a test run backing it does not transfer between agents.
### 0.4 Escalation triggers (stop, write §8.3, wait)
1. An interface in §4 seems wrong or insufficient.
2. A needed dependency is not in the allowlist (§2, ADR-011).
3. A spec requirement cannot be met without violating another.
4. A migration already applied needs changing (write a new migration instead — if that's impossible, escalate).
5. The Debugger believes a failure is architectural, not a bug.
### 0.5 Scope discipline
The fastest way to fail PR-0 is to grow it. Anything not in spec §3 scope or milestones §5 is out — even if trivial, even if "obviously useful". Record ideas in `docs/backlog.md` instead of implementing them.
---
## 1. Objective (summary — full version in spec §0/§3)
Found the `paper-rag` repository from zero: a working RAG core (local PDFs → chunks → local embeddings → Chroma → retrieval → `ask`) built on top of the PR-0 foundations (canonical config, SQLite persistence with provenance, two provider clients behind one protocol, model policy engine, evaluation harness with golden-set import and a retrieval baseline). Explicitly out: GUI, RRF, technique cards, Lean, MCP, concepts/discovery reconstruction, arXiv/Semantic Scholar (spec §3, Appendix A.3).
---
## 2. Architecture Decision Records
The Implementer copies each ADR into `docs/adr/ADR-0NN-<slug>.md` during M0 (verbatim, one file each). ADRs are append-only; superseding one requires a new ADR referencing the old.
**ADR-001 — Runtime and packaging.** Python ≥3.12. `pyproject.toml` with setuptools backend. Install path is `python -m venv venv && pip install -e ".[dev]"` — matches spec §17 acceptance criterion 1. No uv/poetry (nothing against them; one fewer tool for agents and CI).
**ADR-002 — Lint, format, types.** `ruff` for linting *and* formatting (single tool, `ruff check` + `ruff format --check` in CI/tests). Type hints are mandatory on all public functions and dataclasses/models. `mypy` is deferred to PR-1 (third-party stubs for chromadb/sentence-transformers are a known time sink; recorded so it isn't relitigated).
**ADR-003 — Persistence.** Stdlib `sqlite3` with a thin repository layer. No ORM. Migrations are numbered SQL files in `migrations/` (`0001_init.sql`, …) applied in order by a small runner that records applied versions in a `schema_migrations` table. Rationale: zero magic, easy for any agent to read, spec §5 satisfied without Alembic/SQLAlchemy. Connections use `PRAGMA foreign_keys=ON` and WAL mode.
**ADR-004 — Configuration.** Pydantic v2 models. Non-secret config in `config.yaml` (providers, models, tasks, paths, chunking params); secrets only in `.env` (`ANTHROPIC_API_KEY`, `OPENCODE_API_KEY`, …) loaded via python-dotenv. `config_hash` = sha256 over the canonical JSON dump of the *validated non-secret* config; stored on every run/record that the spec requires provenance for. Startup validates config fully before any command runs (spec §7).
**ADR-005 — Provider layer.** One `LLMProvider` protocol (§4.3); exactly two implementations: `AnthropicMessagesProvider` (official `anthropic` SDK) and `OpenAICompatibleProvider` (official `openai` SDK with `base_url`) — the latter covers OpenCode Go, OpenAI, OpenRouter, local servers. Clients do transport only: no retries, no fallback, no policy inside clients. Retries live in a `RetryPolicy` wrapper (bounded, jittered backoff on retryable statuses); fallback lives in the policy engine only. Every real call persists a generation record (tokens, model, provider, latency, status, cost estimate) before returning.
**ADR-006 — Policy engine.** A pure decision layer in front of all generation: input (task name, optional collection, config) → `RoutingDecision` (ordered model chain, per-model params, budget, `fallback_allowed`). Collection `allowed_providers` filtering happens here, before routing and before fallback. Evaluation tasks always get `fallback_allowed=False` (spec §10–11). Decisions are logged with reasons.
**ADR-007 — RAG core.** Per Appendix A: `pypdf` for extraction, `langchain-text-splitters` `RecursiveCharacterTextSplitter` (size/overlap from config), `sentence-transformers` with `bge-small-en-v1.5` default (local, no API cost to index), Chroma `PersistentClient` at `data/chroma_db/`. Deterministic IDs: `paper_id = sha256(file_bytes)[:16]`, `chunk_id = f"{paper_id}:{chunk_index:04d}"`. `add_chunks` is idempotent by chunk_id and reports added vs. already-present. `ask` = retrieve top-k → generate **through the policy engine and provider layer** with source citations (title/authors per paper used). Never instantiate a provider SDK client outside `providers/`.
**ADR-008 — Testing.** Pytest. No network in the default test run: providers are tested against fake transports; embeddings in tests come from a deterministic hash-based fake registered via the same interface as the real embedder; Chroma runs against a tmp dir. Tests that hit real APIs or download the real embedding model are marked `@pytest.mark.external` and excluded by default. Fixtures: 2–3 tiny PDFs generated by a script (`tests/fixtures/make_fixtures.py`, reportlab in dev deps) and committed.
**ADR-009 — Evaluation data.** Golden sets are JSONL, validated on import by pydantic schemas matching spec §10 (including 10.4 hint payloads and the v0 `paper_id`/`span_hint` identifier rule). Imports, runs, per-example results and metrics are persisted in SQLite; reports render to Markdown (stdout and `reports/`).
**ADR-010 — Logging and errors.** Stdlib `logging` with a module-level logger per file; no `print` in library code (CLI output goes through rich console). Exceptions: a small hierarchy (`PaperRagError` → `ConfigError`, `ProviderError`, `PolicyError`, `IngestError`, `EvalError`). Library code raises; only the CLI layer catches-and-renders.
**ADR-011 — Dependency allowlist.** Runtime: `typer`, `rich`, `pydantic`, `python-dotenv`, `pyyaml`, `anthropic`, `openai`, `chromadb`, `sentence-transformers`, `pypdf`, `langchain-text-splitters`. Dev: `pytest`, `ruff`, `reportlab`. Anything else → escalation (§0.4.2).
---
## 3. Repository layout (authoritative; spec §12)
```text
paper-rag/
  pyproject.toml
  config.yaml                # non-secret defaults, validated at startup
  .env.example
  migrations/
    0001_init.sql
  src/paper_rag/
    __init__.py
    cli.py                   # typer app; the ONLY layer that prints
    config/                  # pydantic models, loader, config_hash
    db/                      # connection, migration runner, repositories
    providers/               # protocol, anthropic client, openai-compatible client, retry
    policy/                  # policy engine, budgets, decisions
    core/                    # ingest.py, chunking.py, embeddings.py,
                             # vectorstore.py, retrieval.py, ask.py
    eval/                    # schemas, importer, runner, metrics, report
  tests/
    fixtures/                # tiny PDFs + golden-set samples + make_fixtures.py
    ...
  docs/
    specs/pr0.md             # the spec (copied in, never edited by agents)
    adr/                     # ADR-001..011 (from §2)
    plans/pr0-plan.md        # this file
    handoffs/                # §8 artifacts, one file per handoff
    backlog.md               # out-of-scope ideas parking lot
  data/
    raw_pdfs/.gitkeep
    chroma_db/               # gitignored
```
---
## 4. Interfaces (frozen for PR-0 — changes require escalation)
Signatures are contracts; bodies, private helpers and exact field validation are Implementer judgment. All models are pydantic unless noted.
### 4.1 Config
```python
class AppConfig(BaseModel):
    providers: dict[str, ProviderConfig]      # type: "anthropic" | "openai-compatible"
    models: dict[str, ModelConfig]            # capabilities + params + pricing snapshot
    tasks: dict[str, TaskConfig]              # ordered models, budgets, fallback flags
    chunking: ChunkingConfig                  # size, overlap
    retrieval: RetrievalConfig                # top_k
    paths: PathsConfig
    @classmethod
    def load(cls, path: Path, env: Mapping[str, str]) -> "AppConfig": ...
    @property
    def config_hash(self) -> str: ...         # sha256, secrets excluded
```
### 4.2 Persistence
```python
class Database:
    def __init__(self, path: Path): ...
    def migrate(self) -> list[str]            # returns applied migration ids
# Repositories (one class per aggregate, narrow methods, no generic .save(anything)):
PapersRepo, GenerationRecordsRepo, RetrievalRunsRepo,
EvalDatasetsRepo, EvalRunsRepo
```
Every table the spec marks as provenance-bearing includes: `model_id, provider, prompt_version, config_hash, created_at, fallback_used, input_tokens, output_tokens, estimated_cost, status` (spec §5).
### 4.3 Providers
```python
class GenerationRequest(BaseModel):
    task: str
    system: str
    messages: list[Message]                    # role: "user" | "assistant"
    max_tokens: int
    params: dict[str, Any] = {}                # per-model, from config; may be empty
class GenerationResult(BaseModel):
    text: str
    model_id: str
    provider: str
    input_tokens: int
    output_tokens: int
    stop_reason: str
    latency_ms: int
    record_id: int                             # persisted generation record
class LLMProvider(Protocol):
    def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult: ...
```
Invariants: clients never retry, never fall back, never read task config; they receive fully resolved `model_id` + params. Persisting the generation record is done in the shared call path (one place), not per client.
### 4.4 Policy engine
```python
class RoutingDecision(BaseModel):
    chain: list[str]                # ordered model_ids; length 1 when fallback disallowed
    params_by_model: dict[str, dict]
    budget: Budget                  # max cost per request / per job
    fallback_allowed: bool
    reason: str                     # human-readable, logged
class PolicyEngine:
    def __init__(self, config: AppConfig): ...
    def decide(self, task: str, collection: str | None = None) -> RoutingDecision: ...
def generate_with_policy(
    engine: PolicyEngine, providers: ProviderRegistry,
    task: str, request: GenerationRequest, collection: str | None = None,
) -> GenerationResult: ...          # walks the chain, enforces budget, records fallback_used
```
Invariants: `collection.allowed_providers` filters the chain *before* anything else; a task with `fallback_disabled` (all `evaluation` tasks) gets a chain of length 1; exhausting the chain raises `PolicyError` — it never silently succeeds.
### 4.5 RAG core
```python
def ingest_pdf(path: Path) -> Paper                       # Paper: id, title, authors, text, source_path
def chunk_paper(paper: Paper, cfg: ChunkingConfig) -> list[Chunk]
class VectorStore:                                        # Chroma-backed
    def add_chunks(self, chunks: list[Chunk]) -> AddReport    # added vs existing (idempotent)
    def query(self, text: str, top_k: int) -> list[Hit]       # Hit: chunk_id, paper_id, title, chunk_index, score, text
    def list_papers(self) -> list[PaperSummary]
    def get_paper_text(self, paper_id: str) -> str            # chunks ordered by chunk_index
def retrieve(store: VectorStore, question: str, top_k: int) -> list[Hit]
def ask(question: str, *, deps: AskDeps) -> Answer        # Answer: text, sources: list[SourceRef], record_id
```
Invariant: `ask` calls `generate_with_policy` with task `"ask"` — it has no knowledge of providers.
### 4.6 Evaluation harness
```python
def import_dataset(path: Path, dataset_id: str) -> ImportReport   # validates spec §10 schemas, incl. 10.4
def run_retrieval_baseline(dataset_id: str, *, signal: str = "baseline_v0") -> int   # eval_run_id
def render_report(eval_run_id: int) -> str                        # markdown
```
Hit rule (v0, spec §10): a retrieved chunk counts as a hit for a positive when `chunk.paper_id == positive.paper_id` (and within `span_hint` when declared and checkable). Metrics: hit@5, MRR, abstention accuracy. Eval runs must show `fallback_used = false` always.
---
## 5. Milestones (implement strictly in order)
Each milestone ends with: full test suite green, `ruff check` + `ruff format --check` clean, one or more commits from spec §16, and (if handing off) a §8.1 note. "Read" lists the only context the Implementer needs to load for that milestone — do not re-read the whole repo each time.
### M0 — Scaffold and ADRs *(spec commits 1–2)*
**Read:** this plan §2–§3; spec §12, §15 step 1.
**Do:** repository layout §3, pyproject with allowlisted deps, ruff + pytest config, `.env.example`, `.gitignore` (venv, `.env`, `data/chroma_db/`, `__pycache__`), copy spec + this plan into `docs/`, write ADR files from §2, create `docs/backlog.md` and `docs/handoffs/`. One trivial smoke test (`import paper_rag`).
**Done when:** fresh `venv + pip install -e ".[dev]" && pytest` passes on a clean clone.
### M1 — Config layer *(commit 3)*
**Read:** §4.1; ADR-004; spec §7.
**Do:** pydantic models, YAML+env loader, full startup validation (unknown keys rejected; task model refs must exist in `models`; model provider refs must exist in `providers`), `config_hash`, a committed `config.yaml` default matching spec §7 (including the OpenCode Go note — no anthropic-messages provider for it).
**Done when:** invalid configs fail with actionable messages (tested); hash is stable across key order.
### M2 — Persistence *(commit 4)*
**Read:** §4.2; ADR-003; spec §5.
**Do:** `0001_init.sql` with all PR-0 tables incl. provenance columns and `schema_migrations`; migration runner; repositories with the narrow methods the later milestones need (check §4.5–§4.6 consumers before finalizing).
**Done when:** `paper-rag db migrate` idempotent; repo round-trip tests pass on tmp DBs.
### M3 — Provider layer *(commits 5–7)*
**Read:** §4.3; ADR-005; spec §7–§8.
**Do:** protocol + request/result models; shared call path that persists generation records; `AnthropicMessagesProvider`; `OpenAICompatibleProvider`; `RetryPolicy` wrapper. Fake transports for tests (inject the SDK client or a transport callable — Implementer's choice, but tests must not monkey-patch SDK internals).
**Done when:** both clients pass the same contract test suite against fakes; a generation record row exists after every call, including failed ones (`status`).
### M4 — Policy engine *(commit 8)*
**Read:** §4.4; ADR-006; spec §8–§9 (policies), §10–§11 (eval constraints).
**Do:** `PolicyEngine.decide`, `generate_with_policy` with chain walking, budget enforcement, `fallback_used` recording, collection `allowed_providers` filtering, eval `fallback_disabled`.
**Done when:** table-driven tests cover: normal route, fallback route, fallback forbidden, provider filtered by collection, budget exceeded, chain exhausted → `PolicyError`.
### M5 — RAG core *(commit 9)*
**Read:** §4.5; ADR-007; spec Appendix A.2/A.4; spec §13.6–13.7 (fixtures).
**Do:** ingest, chunking, embeddings interface (real + deterministic fake), `VectorStore`, `retrieve`, `ask` via policy engine; fixture generator + committed tiny PDFs.
**Done when:** end-to-end test: fixtures indexed → `retrieve` returns expected papers → `ask` (fake provider) returns an answer with correct source refs; `add_chunks` re-run reports 0 added; none of Appendix A.4's defects reproduced (no full-corpus reprocessing, no direct SDK use, no silent truncation).
### M6 — Evaluation harness *(commits 10–11)*
**Read:** §4.6; ADR-009; spec §10 (all), §11.
**Do:** JSONL schemas incl. hint payloads (10.4), importer with validation report, retrieval baseline runner persisting per-example results, metrics (hit@5, MRR, abstention), markdown report. Sample golden-set fixture files (synthetic, tied to the fixture PDFs).
**Done when:** importing an invalid dataset fails loudly with line numbers; a baseline run over fixtures produces a report with the three metrics and `fallback_used=false` throughout.
### M7 — CLI *(commit 12)*
**Read:** spec §11.4 + Appendix A.2 command lists; ADR-010.
**Do:** typer commands — core: `add-pdf`, `add-pdfs-dir`, `list-papers`, `ask`; foundations: `db migrate`, `config validate`, `providers validate`, `eval import`, `eval run`, `eval report` (exact names per spec §11.4). Reserved A.3 names are *not* registered — no fake stubs.
**Done when:** `--help` is coherent; CLI tests (typer runner) cover happy path + one failure path per command; library code still prints nothing.
### M8 — Hardening and docs *(commits 13–14)*
**Read:** spec §13 (test plan), §17 (acceptance).
**Do:** close test-plan gaps, README (install, quickstart transcript, command reference, how to add a provider/model in config), `docs/operating-guide.md` (running evals, reading reports, where records live), final pass of §7 checklist below.
**Done when:** every item in §7 is checked and demonstrated.
---
## 6. Test-plan mapping
Spec §13 governs. Placement convention: `tests/test_<module>.py` mirrors `src/paper_rag/<module>`; contract tests shared by both providers live in `tests/test_provider_contract.py`; the end-to-end fixture flow in `tests/test_e2e_core.py`; eval flow in `tests/test_e2e_eval.py`. Default run = no network, no real model downloads (`-m "not external"` is the default via pytest config).
## 7. Definition of done (mirrors spec §17)
1. Clean clone installs (venv + pip) and runs.
2. End-to-end core works: index fixtures, retrieval query, `ask` with mocked provider.
3. Migrations idempotent; all provenance columns populated in real flows.
4. Both provider clients pass the shared contract tests; no SDK usage outside `providers/`.
5. Policy engine: eval tasks cannot fall back; collection provider filtering enforced pre-routing.
6. Golden-set import validates §10 schemas incl. 10.4; baseline run + report reproducible.
7. `ruff check`, `ruff format --check`, full pytest: green.
8. README + operating guide allow the human owner to run everything without reading source.
9. Nothing from spec §3 exclusions implemented; `docs/backlog.md` holds any parked ideas.
10. First push to a remote exists (the repo never lives in one place again).
## 8. Handoff templates (files in `docs/handoffs/`, named `NN-<from>-to-<to>.md`)
### 8.1 Implementer → Debugger
```text
Milestone / commit sha:
Failing tests (exact node ids):
Expected vs actual (paste minimal output):
What I tried:
Suspicion (one paragraph max):
Files touched this session:
Out of bounds for this fix (interfaces/ADRs involved):
```
### 8.2 Debugger → Implementer
```text
Commit sha of fix:
Root cause class: [code logic | missing context | harness/tooling | test ambiguity | suspected architecture]
Root cause (short):
Diff summary (files + one line each):
Tests now passing / still failing:
Architecture escalation needed: [no | yes → see escalation file NN]
```
### 8.3 Escalation → Planner/Human
```text
Blocking milestone:
Question (one sentence):
Why the spec/plan doesn't answer it:
Options considered (A/B, one line each, with consequences):
Recommendation:
Work that can continue meanwhile:
```
## 9. Pattern for future PRs
- Every PR gets its own plan at `docs/plans/prN-plan.md`, authored by the planner **before** implementation, with the same skeleton: agent protocol → ADRs (new ones only) → interfaces → ordered milestones → done checklist. This file is the template.
- ADRs are append-only across PRs; the numbering continues (PR-1 starts at ADR-012).
- Known PR-1 obligations created by PR-0's decisions: golden set A migration from `paper_id`/`span_hint` to `proof_id` (spec §10), `ProofUnit` segmentation, and the mypy decision revisit (ADR-002).
- The spec for each PR is versioned separately in `docs/specs/`; agents never edit a spec — scope changes produce a new spec version approved by the human owner.
- Roadmap reference: spec §19 (PR-1 ProofUnits, PR-1.5 concepts/discovery + external sources, PR-2 retrieval fusion, …).
