# PR-3 Implementation Plan — Socratic engine CLI, N1–N4 hint contracts, unlock telemetry
**Author:** Claude Fable 5 (planner role)
**Implements:** PR-3 as scoped by PR-0 spec §19 ("motor socrático CLI, contratos N1–N4,
telemetría de nivel que destraba"), consuming what earlier PRs delivered: hint-bench-v0 +
blind review with the §11.3 rubric (PR-0), validated ProofUnits + technique cards (PR-1),
fused retrieval with the experimental gate (PR-2).
**Spec status:** no separate PR-3 spec; this plan is the scope authority. The PR-0 spec stays
authoritative for everything it defines (§4.3 policy order, §4.4 traceability, §5 schema
conventions incl. the privacy rule on stored content, §6 idempotency, §10.4 hint-bench,
§11.3 rubric, A.4 anti-defects). A later PR-3 spec reverts precedence.
**Roles for PR-3:** Implementer **Kimi K3**; Debugger GPT-5.6 Sol (same reassignment terms as
the PR-2 plan: each takes the full rights and limits of the role). Planner reviews the PR
before the owner merges.
**File destination:** `docs/plans/pr3-plan.md`, committed in S0.

---

## K3 onboarding — deltas only (PR-2 conventions all still apply)
New reading beyond what you already know: `src/paper_rag/eval/runner.py::run_model_output`
and `eval/blind_review.py` (the type-B + rubric machinery you will extend),
`retrieval/service.py::fused_retrieve` (your grounding source), `cards/` (technique
vocabulary), `docs/handoffs/04` (glm span-validation note — relevant to hint grounding
quality on non-Claude models). The config task `proof_guidance` already exists (PR-0
config) — Socratic generation routes through it; you add no provider code.

## G. Entry gate
1. PR-2 merged (done: PR #3, merge commit `a3a7297`). No open review findings.
2. Owner answers §Q (escalation policy, violation handling, session cost cap).
3. Recorded, not blocking: the owner's real-corpus evidence loop (×50 validation,
   `analogies-v1`, baseline-vs-fusion comparison, gate thresholds). Development is
   fixture-driven as always; the *real-corpus Socratic trial* in the runbook requires that
   loop to have produced validated units and cards. S0 records its status in the handoff.

## 1. Objective
A CLI tutoring loop: the user brings a theorem statement and their progress; the system
returns **hints at escalating levels N1–N4**, grounded in analogous validated ProofUnits and
technique cards via fused retrieval, under **explicit per-level disclosure contracts**
enforced by a deterministic guard — and records **which level unblocked the user**, so hint
quality becomes measurable (spoiler overshoot, unlock distribution) instead of anecdotal.

Explicitly OUT: automatic LLM judge (human rubric remains the judge, per spec §11.1's
restraint), interactive REPL mode (CLI commands only in v0 — backlog), formalization/Lean
(PR-4+), definitive gate calibration, concepts/discovery, GUI, MCP, final taxonomy.
Retrieval and guard checks make zero provider calls; only hint generation calls a model,
through `generate_with_policy` on task `proof_guidance`.

## 2. New ADRs (K3 copies to `docs/adr/` in S0)

**ADR-024 — Socratic sessions: model, persistence, privacy.** Migration
`0005_socratic_sessions.sql`: `socratic_sessions` (id uuid, project_id FK, statement,
user_progress, collection, status `active|unblocked|paused|closed`, unlock_level NULL,
unlock_note, created/updated) and `socratic_turns` (id, session_id FK, level 1–4 CHECK,
hint_text, job_id FK, guard_passed, guard_violations_json, retrieval_context_ids_json,
created_at, UNIQUE(session_id, level)). Privacy boundary per spec §5.1: the user's statement
and progress live in these local canonical tables (like their PDFs — local SQLite is the
user's own state); `provider_calls` continues to store hashes/metadata only, never the
content. Every turn is reachable from a job (§4.4). §5.2's future entities remain untouched;
these two tables are PR-3's only schema additions.

**ADR-025 — N1–N4 disclosure contracts.** Contracts are data, not prose: a
`HintContract {level, may: [...], must_not: [...]}` table in code, one prompt template per
level (`hint_v1_n1`..`hint_v1_n4`), and monotonic escalation (a session's next hint level is
at most current+1; per §Q1). The ladder:
- **N1 — Orientation.** May: restate the goal in the user's terms, ask one guiding question,
  name the broad *area* ("this resembles a compactness argument's shape"). Must not: name a
  specific technique from the cards vocabulary, cite or quote any retrieved statement/proof,
  give any proof step.
- **N2 — Technique pointer.** May: name the expected technique(s) and identify the analogous
  source (title + statement reference). Must not: describe how the analogous proof executes,
  quote proof text, give the user's proof steps.
- **N3 — Analogy walkthrough.** May: explain how the analogous proof uses the technique and
  map correspondences onto the user's problem. Must not: perform the user's proof steps.
- **N4 — Concrete step.** May: give the single next concrete step of the user's proof.
  Must not: provide a complete proof.
The rubric's `contract_compliance: 0–2` (spec §11.3) now scores exactly these definitions;
the contract table is quoted in the review export instructions so human scorers judge
against the same text the generator was held to.

**ADR-026 — Deterministic contract guard.** `check_contract(level, hint_text, retrieved,
technique_vocab) -> GuardReport` runs BEFORE a hint is displayed or a turn marked ok. v0
checks (deterministic only; no LLM judging): (1) verbatim-leak: any ≥8-token contiguous
overlap (casefolded, whitespace-normalized) between hint and retrieved `proof_text` is a
violation at N1–N2; ≥20-token at N3; none at N4 for *statement* text quoted with citation.
(2) technique-name mention at N1: any technique string from the retrieved cards' vocabulary
appearing in the hint. (3) step-leak at N1: hint contains fenced math/derivation blocks or
enumerated proof steps (regex heuristic, documented). Violation handling per §Q2 (fail
closed recommended): the turn persists with `guard_passed=0` + violations, the job is marked
succeeded (the generation happened; provenance is real), and the CLI shows a safe refusal
naming the violation class instead of the hint. No silent regeneration in v0 — retry policy
is backlog. The guard's own false-positive risk is why violations are *recorded verbatim in
the turn row*: the owner can audit every withheld hint.

**ADR-027 — Grounded hinting through fusion + gate.** Each session resolves retrieval ONCE
at start (`fused_retrieve` over statement + progress; context frozen and stored on the
session via turn context ids) so all levels of one session are grounded in the same evidence
(spec §4.2's same-context principle applied to tutoring). Gate abstain ⇒ the session enters
**ungrounded mode**: N1 is permitted (generic Socratic orientation, with an explicit "no
analogous corpus material found" notice in the hint), N2–N4 are refused with an actionable
message (they would have to invent techniques/analogies). Re-running `socratic start` after
indexing more material creates a new session; sessions never silently re-retrieve.

**ADR-028 — Unlock telemetry.** `socratic unblocked <session> --level Nk [--note]` sets
`unlock_level` and closes the session. Metrics (per corpus, rendered by `socratic report`):
unlock-level distribution, median unlock level, **spoiler overshoot** (levels served beyond
the unlock level, from turns), sessions abstained/refused, guard-violation rate by level,
cost per session (sum of the session jobs' provider_calls). Telemetry is descriptive; nothing
auto-tunes contracts or prompts. Report carries the same experimental framing discipline as
PR-2: small-n warnings when sessions < 20.

**ADR-029 — socratic-hints evaluation runs.** `eval run hint-bench-v0 --task socratic-hints
--models-config routing.yaml [--levels 1,2,3]` extends the PR-0 type-B runner: for each
(example, model, level) it generates a hint through the SAME contract/prompt/guard machinery
as live sessions (statement + user_progress from the §10.4 payload; grounding via fusion over
the fixture/owner corpus), persists outputs as result rows (signal `model_output`, level in
metadata), resumable per (example, model, level), per-example error isolation. Blind export
stays model-blind (existing invariant + test) and now includes the guard's `GuardReport` per
row — guard flags are model-agnostic pre-screens for the human scorer, shown next to the
§11.3 rubric fields. Requested-vs-effective model mismatch invalidates the run (§4.2,
already enforced by the PR-0 runner — reused, not reimplemented).

## 3. Repository layout (deltas only)
```text
migrations/0005_socratic_sessions.sql
src/paper_rag/socratic/            # contracts.py, guard.py, prompts.py, engine.py, telemetry.py
src/paper_rag/eval/socratic_runner.py
tests/test_socratic_contracts.py, test_socratic_guard.py, test_socratic_engine.py,
tests/test_socratic_telemetry.py, test_e2e_socratic.py
docs/adr/ADR-024..029-*.md
docs/runbooks/pr3-socratic-loop.md
```

## 4. Interfaces (frozen for PR-3 — changes require escalation)
```python
# socratic/contracts.py
HintLevel = Literal[1, 2, 3, 4]
class HintContract(BaseModel): level: HintLevel; may: list[str]; must_not: list[str]
CONTRACTS: dict[HintLevel, HintContract]           # the ADR-025 ladder, as data
HINT_PROMPT_VERSION = "hint_v1"

# socratic/guard.py
class GuardViolation(BaseModel): check: str; level: HintLevel; detail: str
class GuardReport(BaseModel): passed: bool; violations: list[GuardViolation]
def check_contract(level: HintLevel, hint_text: str, *,
                   retrieved_units: list[sqlite3.Row],
                   technique_vocab: list[str]) -> GuardReport

# socratic/engine.py
@dataclass(frozen=True)
class SocraticDeps:
    config: AppConfig; engine: PolicyEngine
    provider_factory: Callable[[], ProviderRegistry]   # lazy, PR-2 ask pattern
    fusion: FusionDeps; jobs: JobsRepo
    sessions: SocraticSessionsRepo; turns: SocraticTurnsRepo
    proof_units: ProofUnitsRepo; cards: TechniqueCardsRepo
    project_id: str; collection: str | None = None
    prompt_version: str = HINT_PROMPT_VERSION

def start_session(statement: str, user_progress: str, *, deps: SocraticDeps) -> SessionStart
    # SessionStart: session_id, grounded: bool, gate: GateDecision, first_turn: HintTurn | None
def request_hint(session_id: str, *, deps: SocraticDeps,
                 level: HintLevel | None = None) -> HintTurn
    # None = next level (monotonic, §Q1); HintTurn: level, hint_text | refusal, job_id,
    # guard: GuardReport, context_ids: list[str]
def mark_unblocked(session_id: str, level: HintLevel, *, deps: SocraticDeps,
                   note: str | None = None) -> None

# socratic/telemetry.py
def render_socratic_report(*, sessions: SocraticSessionsRepo,
                           turns: SocraticTurnsRepo, calls: ProviderCallsRepo) -> str

# eval/socratic_runner.py
def run_socratic_hints(dataset_id: str, model_ids: list[str], *, deps: SocraticEvalDeps,
                       levels: list[HintLevel] | None = None) -> int

# db: SocraticSessionsRepo, SocraticTurnsRepo (narrow, PR-0 repo style)
```
Invariants: hint generation only via `generate_with_policy("proof_guidance", ...)` — never a
provider client, never bypassing the policy engine; the guard runs before display AND before
a turn is marked passed; session context is retrieved once and frozen (ADR-027); gate
abstain blocks N2–N4; every turn traceable to a job; eval blind export contains no model
identity (regression-tested against the new fields); session cost cap (§Q3) checked before
each generation → exceeded ⇒ session `paused`, resumable after the owner raises the cap;
zero provider calls in the default test suite.

## 5. Milestones (strict order; each ends green: pytest + ruff + mypy, committed)
"Read" lists the only context needed per milestone.
- **S0 — Gate + scaffolding.** *Read:* §G; ADR-003 (migrations); `config/schema.py`.
  *Do:* commit this plan; copy ADR-024..029; migration 0005 + repos + round-trip tests
  (empty-DB and PR-2-DB upgrade paths, the established pattern); config addition
  `socratic: {max_cost_per_session_usd (§Q3), levels_max: 4}` with validation tests; record
  the owner evidence-loop status in the S0 commit message or handoff note.
- **S1 — Contracts + prompts.** *Read:* ADR-025; PR-0 spec §11.3. *Do:* `CONTRACTS` table,
  four prompt templates rendering statement/progress/context per level, unit tests asserting
  each template mentions only its level's `may` classes; contract text export helper (for
  the blind-review instructions).
- **S2 — Guard.** *Read:* ADR-026. *Do:* the three deterministic checks with fixtures
  seeding known leaks (verbatim proof text at N1, technique name at N1, step block at N1;
  clean hints pass at every level); fail-closed behavior unit-tested.
- **S3 — Session engine.** *Read:* ADR-027; `retrieval/service.py`; `core/ask.py` (lazy
  provider + abstention pattern to mirror); `providers/registry.py::ensure_job`. *Do:*
  `start_session` / `request_hint` / `mark_unblocked` with: fusion grounding frozen at
  start, gate-abstain ungrounded mode (N1 allowed with notice, N2+ refused — tested),
  monotonic escalation (§Q1) enforced, per-turn jobs with §6 idempotency (statement+progress
  hash, level, prompt, model, config), cost cap → `paused` before the provider call (PR-2
  budget-pause pattern), guard wired between generation and persistence/display.
- **S4 — Telemetry.** *Read:* ADR-028. *Do:* unlock recording, `render_socratic_report`
  with all ADR-028 metrics + small-n warning; tests over synthetic session sets with known
  distributions.
- **S5 — Eval runs.** *Read:* ADR-029; `eval/runner.py::run_model_output`;
  `eval/blind_review.py`. *Do:* `run_socratic_hints` (per (example, model, level), resumable,
  error-isolated, guard reports attached); blind export blindness regression test extended to
  the new fields; requested/effective mismatch invalidation reused and tested through this
  path; eval report renders guard-violation rates per level/model.
- **S6 — CLI + runbook.** *Read:* `cli.py` wiring pattern; PR-2 runbook as style model.
  *Do:* `paper-rag socratic start|hint|unblocked|show|list|report`, `eval run … --task
  socratic-hints --levels`; CLI happy + failure paths per command (fake provider through a
  real registry, the established pattern); `docs/runbooks/pr3-socratic-loop.md`: the
  operator loop (index → validate units → cards → socratic session → unblocked → report) and
  the hint-bench blind-review cycle end to end.
- **S7 — Hardening + delivery.** Architecture-invariant additions (socratic/ imports no
  provider clients directly), delivery note per spec §18, handoff
  `docs/handoffs/06-implementer-pr3-complete.md`, backlog updates (REPL mode, guard retry
  policy, LLM judge, learned escalation).

## 6. Definition of done
1. All four contracts encoded as data with per-level template tests; contract text ships in
   the review export.
2. Guard catches every seeded leak class and passes clean hints; violations fail closed,
   recorded verbatim, auditable.
3. Fixture e2e: start → N1 → escalate → unblocked at N2 → telemetry shows unlock=2,
   overshoot=0; all with fake provider, zero network.
4. Gate abstain ⇒ N1-only ungrounded mode with notice; N2+ refused actionably (tested).
5. Session cost cap pauses before the provider call; resumable after cap raise.
6. `socratic-hints` runs are resumable, error-isolated, model-blind on export, guard-annotated,
   and invalidated on requested/effective mismatch.
7. Unlock telemetry persisted and reported with small-n warning.
8. Migrations 0001→0005 clean on empty and PR-2 DBs; pytest + ruff + mypy green; runbook
   sufficient without reading source.
9. Zero provider construction on refusal/abstention paths (PR-2 lazy-registry standard).
10. Nothing from the exclusion list; backlog updated.

## 7. Test-plan mapping
`test_socratic_contracts.py`, `test_socratic_guard.py`, `test_socratic_engine.py`
(grounding, escalation, abstain, cost cap, idempotent turns), `test_socratic_telemetry.py`,
`test_e2e_socratic.py` (full loop + eval run + blind export), plus `test_db.py` additions
for migration 0005 and `test_architecture_invariants.py` extension. Default suite stays
network-free.

## 8. Handoffs
PR-0 plan §8 templates. K3→Sol for debug notes; escalations to the planner. Next handoff
file number: 06.

## Q. Open parameters — owner answers before S1
- **Q1: escalation policy** (recommendation: strict monotonic +1 — a session can never skip
  a level; jumping straight to N4 defeats the telemetry's purpose and the contracts' point).
- **Q2: guard violation handling** (recommendation: fail closed, no auto-retry in v0 — a
  withheld hint costs one manual re-request; a silent retry loop costs money invisibly and
  hides prompt problems the telemetry should surface).
- **Q3: default `max_cost_per_session_usd`** (recommendation: 1.00 — ~3 hints at the
  configured `proof_guidance` request cap with headroom; the owner can raise per session).

## 9. Pattern note for PR-4
PR-4 (statement formalization F1, Lean sandbox, `STATEMENT_ELABORATED`) will finally exercise
`domain/verification.py` — untouched since PR-0 — and the `formalization` task +
`formalization_sessions` future entity (spec §5.2). Socratic sessions' frozen-context and
job-per-turn patterns are the template for formalization sessions. ADR numbering for PR-4
starts at ADR-030.
