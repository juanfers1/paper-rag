# PR-2 Implementation Plan — Three retrievals, RRF fusion, experimental relevance gate, re-evaluation
**Author:** Claude Fable 5 (planner role)
**Implements:** PR-2 as scoped by PR-0 spec §19: "tres retrievals, RRF, relevance/abstention gate
experimental, re-evaluación contra golden set A". The reserved `retrieval_results.signal` values
from spec §5.1 (`statement`, `technique`, `lexical`, `rrf`) name the signals and are used for the
first time here.
**Spec status:** no separate PR-2 spec; this plan is the scope authority (same rule as PR-1:
the PR-0 spec stays authoritative for everything it defines — §4.3 policy order, §4.4 traceability,
§5 schema conventions, §6 idempotency, A.4 anti-defects). A later PR-2 spec reverts precedence.
**Audience:** Implementer for PR-2: **Kimi K3**. Debugger for PR-2: GPT-5.6 Sol. Human owner.
**File destination:** `docs/plans/pr2-plan.md` (Implementer commits it in P0, as with PR-1).

> **Role reassignment (supersedes PR-0 plan §0.1 for PR-2 only).** K3 implements; Sol debugs.
> Each agent takes the full rights and limits of its new role: K3 *may* create source, tests,
> migrations 0004+, and copy ADRs — things the Debugger role forbade; Sol, as Debugger, may not
> edit interfaces, ADRs, applied migrations, or spec-encoding test assertions. Everything else in
> §0 (precedence, artifact-only handoffs, escalation templates, scope discipline) is unchanged.

## K3 onboarding — read this before P0
You debugged this codebase but did not author it, and no chat history transfers (§0.3). Your
complete context is these repo artifacts, in this order:
1. `docs/specs/pr0.md` — the contract; §4.3 policy order, §4.4 traceability, §5 schema
   conventions, §6 idempotency keys, A.4 anti-defects apply to everything you write.
2. `docs/plans/pr0-plan.md` §0 (protocol) and §8 (handoff templates), then this plan in full.
3. `docs/adr/ADR-001..017` — all standing decisions; PR-2 adds 018–023.
4. `docs/handoffs/02` and `03` — what was delivered and which adaptations are already blessed.
Repo conventions you must keep (they are CI-gated or test-asserted): every pydantic model uses
`extra="forbid"`; mypy runs strict-ish on `src/paper_rag` (`disallow_untyped_defs`) so all new
code is fully typed; ruff line length 100; library code never prints (CLI renders via rich);
default pytest is network-free — embeddings in tests use the registered `test-hash`
(`DeterministicHashEmbedder`), fixtures are `tests/fixtures/{category-theory,topology,
computability}.pdf`; provider fakes are injected objects, never SDK monkey-patching; JSON
persisted to SQLite is `json.dumps(..., sort_keys=True)`; timestamps come from SQLite
`datetime('now')` or `datetime.now(UTC)`.

---

## G. Entry gate — all must hold before P1 (P0 may start immediately)
1. PR-1 merged (done: PR #2, merge commit on `main`).
2. The three PR-1 review findings are fixed in P0 with regression tests — never later as
   drive-bys. They are reproduced here in full so this plan is self-contained (the review was
   delivered off-repo):
   a. **`ProofUnitsRepo.correct_and_validate`** (`src/paper_rag/db/repos.py`) UPDATEs the
      primary key to the corrected-boundary id. If a unit already exists at those boundaries
      (same `(paper_id, char_start, char_end, parser_version)`), SQLite raises a raw
      `IntegrityError` out of `import_review`. Fix: detect the collision first and raise
      `EvalError` naming both unit ids and the review_id; test: a `fix` verdict whose corrected
      spans equal another existing unit's spans.
   b. **`import_review`** (`src/paper_rag/segmentation/review.py`) applies verdicts one by one
      with per-statement commits; a correction that fails validation mid-loop (it is validated
      lazily, inside the apply loop) leaves earlier verdicts committed and no evaluation run
      recorded. Fix: validate ALL corrections (including a's collision check) before mutating
      anything, then apply inside one transaction; test: a two-line review file whose second
      line has invalid corrected spans → zero status changes, no evaluation run row.
   c. **`migrate_golden_to_proof_ids`** (`src/paper_rag/eval/migrate_golden.py`) drops v0
      `no_match: true` examples (only counts them as `skipped_no_match_cases`), which starves
      v1 abstention metrics. Fix per ADR-023: copy them into the v1 output schema-converted
      with empty `relevant_sources`; `MigrationReport` keeps the field but it now counts
      *carried* cases; update `tests/test_golden_migration.py` expectations accordingly.
3. Owner answers §Q (RRF k, gate calibration rule, `ask` integration mode).
4. NOT blocking development: the operational ×50/`analogies-v1` corpus outcome. All PR-2 machinery
   is proven on fixtures; the real-corpus re-evaluation is a runbook deliverable (§6.8).

## 0. Agent protocol
Unchanged from PR-0 plan §0. Handoff numbering continues from 03. ADRs start at ADR-018.

## 1. Objective
Add two retrieval signals (`statement`, `technique`) next to a formalized `lexical` signal,
fuse the three with Reciprocal Rank Fusion, put an **explicitly experimental** relevance/
abstention gate over the fused list, and re-evaluate everything against golden set A (v0 and v1)
so the baseline-vs-fusion comparison is a persisted, reproducible report — measurement before
construction, per spec §0.

Explicitly OUT (spec §3/§19): the *definitive* relevance gate, final taxonomy, concepts/
discovery, arXiv/Semantic Scholar, socratic engine (PR-3), Lean/formalization (PR-4+), GUI, MCP.
No provider-calling retrieval: all three signals are local (embeddings, cards, FTS) — retrieval
still costs zero API, only `ask`'s generation step calls providers (A.1 invariant).

## 2. New ADRs (Implementer copies to `docs/adr/` in P0)

**ADR-018 — Retrieval signal architecture.** A `RetrievalSignal` is a named, local, deterministic
ranker: `retrieve(query, top_k) -> list[SignalHit]`. Three implementations, one per reserved
signal value: `lexical` — SQLite FTS5 (BM25 ranking built into stdlib SQLite; no new dependency,
consistent with ADR-011) over a new `chunk_fts` table fed by the same code path as `add_chunks`
and backfillable with `paper-rag index rebuild-lexical`; `statement` — a second Chroma collection
(`statements`) holding one embedding per *validated* ProofUnit statement, synced idempotently by
unit id from SQLite (the ProofUnit store remains canonical; Chroma is derived state and can always
be rebuilt); `technique` — matching the query against technique-card `techniques` + `summary`
via embeddings over cards (same local embedder), candidates being the cards' ProofUnits. Signals
that have no data (no validated units, no cards) return empty lists — they never fail the query.

Prescriptive details (do not redesign): migration `0004_lexical_index.sql` creates FTS5 table
`chunk_fts(chunk_id UNINDEXED, paper_id UNINDEXED, chunk_index UNINDEXED, start_index UNINDEXED,
parser_version UNINDEXED, text, tokenize='unicode61')` — no triggers (chunks live in Chroma, not
SQLite, so there is nothing to trigger on); the `add_chunks` code path inserts into `chunk_fts`
in the same call that adds to Chroma, keyed idempotently by `chunk_id` (delete-then-insert).
`rebuild_lexical_index` drops and refills from the Chroma collection. Lexical rank = FTS5
`bm25(chunk_fts)` ordering; user queries pass through an escaping helper (quote terms so FTS5
syntax characters in user input can never raise). Derived Chroma collections: `statements`
(id = proof_unit id) and `technique_cards_idx` (id = card id); sync = upsert-by-id for current
rows, delete-by-id for rows whose unit is no longer `validated` / whose card no longer exists;
every sync function returns a `SyncReport {added, updated, removed, total}` and is a no-op on
an unchanged second run.

**ADR-019 — RRF fusion.** Plain unweighted RRF: `score(c) = Σ_signals 1/(k + rank_s(c))`,
`k` from config (`retrieval.fusion.k`, default per §Q1), ranks 1-based, candidates absent from
a signal contribute nothing. Ties broken deterministically by candidate id. No per-signal weights
in v0 (they are tuning surface for later, recorded in backlog). Fused output records, per
candidate, the contributing signals and their ranks — the report must be able to say *why* a
candidate ranked where it did (§4.4 traceability applied to retrieval).

**ADR-020 — Candidate normalization.** Signals rank different carriers (chunks, units, cards).
Before fusion every hit is normalized to a `Candidate`: `proof_id` when the carrier is or overlaps
a validated ProofUnit (reusing the ADR-016 span-overlap rule, parser-version checked), else the
chunk id. Two carriers normalizing to the same candidate merge by best rank per signal. Hit rules
stay as in PR-1: v0 golden sets judge by paper/span-hint, v1 by proof-id overlap — fusion changes
*ranking*, never *judging*.

**ADR-021 — Experimental relevance/abstention gate.** A pure function over the fused list:
`GateDecision {abstain: bool, reason: str, top_score: float, supporting_signals: int}`. v0 rule:
abstain when the top fused score is below `retrieval.gate.min_fused_score` OR fewer than
`retrieval.gate.min_signals` signals contributed to the top candidate. The thresholds are
calibrated by a command (`paper-rag eval calibrate-gate <run-id>`) that sweeps thresholds over a
*dev-split* run and reports the operating curve; the owner picks values into config (declarative,
never auto-applied — spec §7 spirit). Sweep grid, so it is not reinvented: `min_signals ∈ {1, 2, 3}`
× `min_fused_score` over the deciles of the observed top-candidate fused scores in that run;
each cell reports no_match detection rate, answerable retention rate, and the §Q2 display metric. Every gate decision is persisted with the run. The gate is
labeled experimental in code, report, and docs; spec §10.3's warning (abstention is not a
calibrated final metric) carries over verbatim into the report footer.

**ADR-022 — Re-evaluation and comparison reports.** New eval task `retrieval-fusion` runs the
three signals + RRF (+ gate) over a golden dataset, persisting per-signal results (signal =
`statement` | `technique` | `lexical`) *and* fused results (signal = `rrf`) in
`retrieval_results`, same resumability semantics as PR-1 runs. `paper-rag eval compare
<run-id> <run-id> ...` renders a side-by-side Markdown table (hit@5, MRR, correct abstentions,
false matches on no_match, per-signal contribution, latency) across runs of the *same dataset*
— refusing cross-dataset comparisons. Reproducibility fields (config hash, git commit, prompt
version, parser version) appear per column.

**ADR-023 — Golden v1 carries abstention cases (supersedes the ADR-016 'skipped' behavior;
does not edit ADR-016).** `migrate_golden_to_proof_ids` copies `no_match: true` examples into
the v1 output unchanged (schema-converted, no positives). Rationale: PR-2's gate metrics need
no_match cases in v1; PR-1 dropped them and only reported the count. A regression test pins the
new behavior; re-migrating an already-migrated v0 file stays idempotent.

## 3. Repository layout (deltas only)
```text
migrations/0004_lexical_index.sql
src/paper_rag/retrieval/            # signals.py (protocol + 3 impls), fusion.py, gate.py,
                                    # candidates.py (normalization), sync.py (statement/card indexes)
src/paper_rag/eval/fusion_runner.py
src/paper_rag/eval/compare.py
tests/test_retrieval_signals.py, test_fusion.py, test_gate.py,
tests/test_e2e_fusion.py, test_eval_compare.py
docs/adr/ADR-018..023-*.md
docs/runbooks/pr2-reevaluation.md
```
`core/retrieval.py` (baseline) is untouched; fusion is a sibling, not a replacement.

## 4. Interfaces (frozen for PR-2 — changes require escalation)
```python
# retrieval/signals.py
class SignalHit(BaseModel):
    signal: Literal["statement", "technique", "lexical"]
    rank: int                              # 1-based within its signal
    score: float                           # signal-native score, information only
    paper_id: str
    chunk_id: str | None; proof_id: str | None
    text: str; start_index: int; parser_version: str

class RetrievalSignal(Protocol):
    name: str
    def retrieve(self, query: str, top_k: int) -> list[SignalHit]: ...

# retrieval/candidates.py
class Candidate(BaseModel):
    candidate_id: str                      # proof_id if resolvable, else chunk_id
    paper_id: str
    per_signal_rank: dict[str, int]
    fused_score: float
def normalize(hits: list[SignalHit], *, proof_units: ProofUnitsRepo) -> list[Candidate]

# retrieval/fusion.py
def rrf_fuse(ranklists: dict[str, list[SignalHit]], *, k: int,
             proof_units: ProofUnitsRepo) -> list[Candidate]

# retrieval/gate.py
class GateDecision(BaseModel):
    abstain: bool; reason: str; top_score: float; supporting_signals: int
def evaluate_gate(candidates: list[Candidate], cfg: GateConfig) -> GateDecision

# retrieval/sync.py — idempotent derived-index maintenance
def sync_statement_index(*, deps: SyncDeps) -> SyncReport     # validated units -> Chroma
def sync_technique_index(*, deps: SyncDeps) -> SyncReport     # cards -> embedding index
def rebuild_lexical_index(*, deps: SyncDeps) -> SyncReport    # chunks -> FTS5 backfill

# top-level
def fused_retrieve(query: str, *, deps: FusionDeps) -> FusionResult
    # FusionResult: candidates, per-signal ranklists, gate: GateDecision

# eval
def run_retrieval_fusion(dataset_id: str, *, deps) -> int      # persists per-signal + rrf rows
def render_comparison(run_ids: list[int], *, runs_repo) -> str # same-dataset only
```
Config additions (all `extra="forbid"` like the rest): `retrieval.fusion {k: int,
signals: list[str]}` and `retrieval.gate {min_fused_score: float, min_signals: int,
enabled: bool}`; `retrieval.mode: Literal["baseline", "fusion"]` consumed only by `ask` (§Q3).

Invariants: signals are local-only (no provider client anywhere under `retrieval/`); fusion
never changes hit-judging rules; empty-data signals degrade to empty ranklists, never errors;
`eval run --task retrieval-fusion` resumes like PR-1 runs; every fused row is explainable
(per-signal ranks persisted); baseline runs remain runnable and comparable after PR-2.

## 5. Milestones (strict order; each ends green: pytest + ruff + mypy, committed)
"Read" lists the only context needed for that milestone — do not re-read the repo each time.
- **P0 — Gate, fixes, scaffolding.** *Read:* §G.2 (exact locations there), the three named
  source files + their tests, ADR-003 (migrations), config schema (`src/paper_rag/config/schema.py`).
  *Do:* §G.2 fixes with regression tests (incl. ADR-023 behavior); copy ADR-018..023; commit
  this plan as `docs/plans/pr2-plan.md`; migration 0004; `retrieval.fusion`/`retrieval.gate`/
  `retrieval.mode` config additions with validation tests.
- **P1 — Lexical signal.** *Read:* ADR-018 prescriptive block; `core/vectorstore.py`
  (`add_chunks`); `db/database.py` (executescript runner). *Do:* `chunk_fts` fed by the
  `add_chunks` path + `rebuild-lexical` backfill; FTS query escaping; ranking sanity tests on
  fixtures; empty-index and hostile-query (`"a AND ("`) degradation tests.
- **P2 — Statement signal.** *Read:* ADR-018; `db/repos.py::ProofUnitsRepo`;
  `core/embeddings.py`. *Do:* `sync_statement_index` (upsert/delete-by-id; rejected units leave
  the index — test it) + retrieval over the `statements` collection with the hash embedder.
- **P3 — Technique signal.** *Read:* ADR-018; `db/repos.py::TechniqueCardsRepo`. *Do:* card
  index sync + retrieval mapping cards → their ProofUnits; empty-cards degradation test.
- **P4 — Fusion.** *Read:* ADR-019, ADR-020; PR-1 hit-rule code (`eval/runner.py::_positive_match`)
  for the overlap rule to reuse in `normalize`. *Do:* `normalize` + `rrf_fuse`: merge-by-best-rank,
  deterministic ties by candidate id, k from config; property test — a candidate ranked top-1 by
  two signals beats any single-signal-only top-1 at equal k.
- **P5 — Gate.** *Read:* ADR-021 (incl. sweep grid). *Do:* `evaluate_gate` + `calibrate-gate`
  sweep; calibration output test on a synthetic run with known separability; "experimental"
  labeling asserted in rendered report text.
- **P6 — Eval + compare.** *Read:* ADR-022; `eval/runner.py` (resume + error-isolation patterns
  to mirror); `eval/report.py`. *Do:* `retrieval-fusion` runner (per-signal + rrf rows, resumable,
  per-example error isolation), `eval compare` renderer with the same-dataset guard, e2e fixture
  test: baseline run + fusion run on one dataset → comparison table with all ADR-022 columns.
- **P7 — CLI + runbook.** *Read:* `cli.py` (Runtime/deps wiring pattern, `cli_errors` decorator);
  `docs/runbooks/pr1-segmentation-x50.md` as the style model. *Do:* `paper-rag index
  rebuild-lexical|sync-statements|sync-techniques`, `paper-rag eval run <ds> --task
  retrieval-fusion`, `paper-rag eval compare`, `paper-rag eval calibrate-gate`, `ask --mode`
  honoring `retrieval.mode` (§Q3); `docs/runbooks/pr2-reevaluation.md`; CLI tests: happy path +
  one failure path per new command, real `ProviderRegistry` with injected fake provider (the
  PR-1 `test_cli.py` pattern).
- **P8 — Hardening + delivery note** per PR-0 spec §18 format; handoff `docs/handoffs/04-…`.

## 6. Definition of done
1. §G.2 findings fixed with regression tests.
2. Three signals return correct, deterministic rankings on fixtures; each degrades to empty
   without error when its data source is empty.
3. RRF output explainable: per-signal ranks persisted for every fused row.
4. Gate decisions persisted; calibration command produces an operating curve from a dev run;
   nothing auto-applies thresholds; experimental labeling present in report output.
5. Same-dataset baseline vs fusion comparison report renders hit@5, MRR, correct abstentions,
   false matches on no_match, per-signal contribution, and reproducibility fields.
6. Fusion eval runs resume after interruption; one failing example does not kill a run.
7. `ask` works in both modes; default per §Q3; baseline behavior byte-identical when
   `retrieval.mode: baseline`.
8. pytest + ruff + mypy green; migrations 0001→0004 clean on empty and on a PR-1 DB.
9. Runbook lets the owner re-evaluate the real corpus without reading source.
10. Nothing from the exclusion list implemented; new tuning ideas (signal weights, learned
    fusion) parked in `docs/backlog.md`.

## 7. Test-plan mapping
`test_retrieval_signals.py` (per-signal ranking, degradation), `test_fusion.py` (RRF math,
normalization, ties), `test_gate.py` (rule, calibration sweep), `test_e2e_fusion.py`
(fixtures → three signals → rrf → gate → persisted run), `test_eval_compare.py` (table,
same-dataset guard), plus `test_db.py` additions for migration 0004 (empty + PR-1 upgrade
paths). Default run stays network-free: hash embedder, no model downloads, FTS5 is stdlib.

## 8. Handoffs
PR-0 plan §8 templates; next file is `docs/handoffs/04-…`. For PR-2 the direction reverses:
Implementer→Debugger notes go K3→Sol (template §8.1), fixes come back Sol→K3 (§8.2).
Escalations (§8.3) still go to the planner/owner. The PR-2 pull request is reviewed by the
planner before the owner merges, as with PR #2.

## Q. Open parameters — owner answers before P1
- **Q1:** RRF `k` (recommendation: 60 — the standard constant; it only needs to be consistent,
  and the compare report is how we'd ever justify changing it).
- **Q2:** gate calibration rule the sweep optimizes for display (recommendation: balanced
  accuracy between no_match detection and answerable recall on the dev split; owner picks the
  final thresholds manually into config).
- **Q3:** `ask` default after PR-2 (recommendation: `retrieval.mode: baseline` until the
  re-evaluation report on the real corpus shows fusion ≥ baseline on hit@5 AND MRR with no
  abstention regression — evidence before switching, per spec §0).

## 9. Pattern note for PR-3
PR-3 (socratic engine, N1–N4 contracts, unlock telemetry) consumes: fused retrieval with gate
(this PR), hint-bench-v0 + blind review (PR-0), technique cards (PR-1). ADR numbering for PR-3
starts at ADR-024.
