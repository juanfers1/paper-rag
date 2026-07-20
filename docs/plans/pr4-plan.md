# PR-4 Implementation Plan — Statement formalization (F1), Lean sandbox, `STATEMENT_ELABORATED`

**Author:** Claude Fable 5 (planner role)
**Implements:** PR-4 as scoped by PR-0 spec §19 and the PR-3 plan's pattern note (§9):
statement formalization — normalizing a user's informal theorem into a `NormalizedInterpretation`,
generating a candidate Lean statement (sorry-bodied), and elaborating it in a sandboxed Lean
compiler to reach `STATEMENT_ELABORATED`. This is the first PR to exercise
`domain/verification.py`, untouched since PR-0.
**Spec status:** no separate PR-4 spec; this plan is the scope authority, subordinate to the
PR-0 spec for everything it already defines (§4.1 verification state machine, §4.4
traceability, §5 schema conventions, §6 idempotency, §7 configuration, §8.4 cost accounting).
**Roles for PR-4:** Implementer **Kimi K3**; planner (Claude Fable 5) reviews the PR before the
owner merges. Same reassignment terms as prior PRs.
**File destination:** `docs/plans/pr4-plan.md`, committed in F0.

---

## G. Entry gate
1. PR-3 merged (done: PR #4, merge commit `9cbe103`). No open review findings.
2. Owner answers §Q (toolchain pinning, tool-execution requirement, sandbox limits,
   confirmation UX).

## 1. Objective
Take a user's informal theorem statement through:
`DRAFT -> INTERPRETATION_PROPOSED -> INTERPRETATION_CONFIRMED -> STATEMENT_GENERATED ->
STATEMENT_ELABORATED`. Elaboration means the generated Lean **statement** (with a `sorry` body)
type-checks standalone in a real, sandboxed Lean 4 + Mathlib toolchain. `STATEMENT_ELABORATED`
is explicitly **not** `PROOF_VERIFIED` (spec §4.1) — no code path in this PR can produce a
`PROOF_*` state; that begins in a later PR once proof search/generation exists.

Explicitly OUT: proof generation/search, proof compilation and verification (`PROOF_*` states),
axiom auditing, GUI, MCP, definitive resource-limit tuning beyond the owner's §Q3 defaults.

## 2. New ADRs (K3 copies to `docs/adr/` in F0; numbering starts at ADR-030 per the PR-3 note)

**ADR-030 — Lean toolchain pinning and identity.** Lean 4 is installed via `elan`; the
Mathlib dependency is pinned in `lake-manifest.json`. `toolchain_id` is derived from the
`lean-toolchain` file content plus a stable hash of `lake-manifest.json`, so any compiled
result records exactly which toolchain produced it (spec §4.4 traceability extended to the
compiler). The owner provisions `elan`/Mathlib on the host; the sandbox refuses to run (not
silently skip) when the pinned toolchain is absent (`refuse_if_toolchain_absent`).

**ADR-031 — Normalized interpretation contract.** Before any Lean is generated, the model
proposes a `NormalizedInterpretation {informal_statement, hypotheses: [...], conclusion,
math_objects: [...]}` from the user's raw statement. This is displayed to the human, who must
explicitly confirm (optionally editing it) before statement generation proceeds — never
auto-confirmed (§Q4). This mirrors the Socratic frozen-context pattern: interpretation is
resolved once and frozen for the rest of the session.

**ADR-032 — Lean as a deterministic, separate pipeline step; `require_tool_execution` relaxed.**
Spec §7 originally required `require_tool_execution: true` for any task invoking a tool-calling
model. The owner decision for PR-4 (recorded here, departing from spec §7 for this task only):
Lean compilation is NOT a model tool call. It is a deterministic subprocess step the engine
runs itself after statement generation, outside the model's tool-calling loop entirely. The
`formalization` task's `require_tool_execution` is therefore relaxed to `false` in
`config.yaml`; the model only ever produces text (the interpretation and the Lean source), and
the engine — not the model — invokes the compiler. This keeps model behavior fully
deterministic and auditable and avoids trusting a model-orchestrated tool call for something
security-sensitive.

**ADR-033 — Sandbox: timeout, memory, network isolation.** Every compiler invocation runs as a
subprocess with: a hard wall-clock timeout (`elab_timeout_s`, default 60s) enforced by
`subprocess` + `SIGKILL` on expiry; a best-effort memory cap (`memory_cap_gb`, default 4)
applied via `resource.setrlimit`, degrading to a documented warning on platforms that reject
process-wide memory rlimits (observed on macOS; Linux cgroup/rlimit enforcement is exact); and
network denial (no outbound sockets) enforced via `sandbox-exec` on macOS / namespace isolation
on Linux where available, with a CPU-time rlimit as an always-available backstop regardless of
platform. `max_cost_per_session_usd` (default 1.00, §Q3) bounds the two model calls
(interpretation + statement generation) per session; compilation itself has no model cost.

**ADR-034 — Human confirmation is mandatory and explicit.** Per owner decision (§Q4): the CLI
always requires an explicit confirm command for the proposed interpretation, with an optional
edit path; `FormalizationConfig.auto_confirm_interpretation` is pinned `Literal[False]` — there
is no configuration that can skip human confirmation, matching the Socratic guard's fail-closed
posture.

**ADR-035 — Cost-cap exhaustion has no PAUSED verification status.** Unlike Socratic sessions
(which have a `paused` lifecycle status), `VerificationStatus` (spec §4.1) has no `PAUSED`
member — its only non-forward, non-terminal option is `FAILED`. A formalization session whose
cost cap would be exceeded before a model call is marked `FAILED` (terminal); the owner starts
a new session (with a raised cap) to retry, rather than resuming the same session. This keeps
the verification state machine exactly as PR-0 defined it — no state is added to accommodate
formalization.

## 3. Repository layout (deltas only)
```text
migrations/0006_formalization.sql
src/paper_rag/formalization/     # interpretation.py, statements.py, lean.py, engine.py
tests/test_formalization_interpretation.py, test_formalization_statements.py,
tests/test_formalization_engine.py, test_lean_sandbox.py, test_verification_guard_pr4.py
docs/adr/ADR-030..035-*.md
```

## 4. Interfaces (frozen for PR-4 — changes require escalation)
```python
# domain/verification.py (addition only; assert_verification_evidence/assert_transition frozen)
class StatementElaborationEvidence(BaseModel): ...
def assert_statement_elaborated(evidence: StatementElaborationEvidence) -> None

# formalization/interpretation.py
class NormalizedInterpretation(BaseModel):
    informal_statement: str; hypotheses: list[str]; conclusion: str; math_objects: list[str]
def render_interpretation_prompt(statement_text: str) -> tuple[str, str]
def parse_interpretation(raw_text: str) -> NormalizedInterpretation

# formalization/statements.py
class GeneratedStatement(BaseModel): lean_source: str; declaration_name: str
def render_statement_prompt(interpretation: NormalizedInterpretation) -> tuple[str, str]
def parse_statement_response(raw_text: str) -> GeneratedStatement  # must contain `sorry`

# formalization/lean.py
class CompileRequest(BaseModel): session_id, lean_source, toolchain_id, timeout_s, memory_cap_gb
class CompileResult(BaseModel): exit_code, timed_out, target_declaration_exists,
    unsolved_goals, transitive_axioms, compiled_source_hash, stdout, stderr, duration_ms
class LeanCompiler(Protocol): def compile(self, request: CompileRequest) -> CompileResult

# formalization/engine.py
@dataclass(frozen=True)
class FormalizationDeps:
    config: AppConfig; engine: PolicyEngine
    provider_factory: Callable[[], ProviderRegistry]
    jobs: JobsRepo; sessions: FormalizationSessionsRepo; compiler_runs: CompilerRunsRepo
    project_id: str; collection: str | None = None

def start_formalization(statement_text: str, *, deps: FormalizationDeps) -> FormalizationStep
def confirm_interpretation(session_id: str, *, deps: FormalizationDeps,
                           edited: NormalizedInterpretation | None = None) -> FormalizationStep
def generate_statement(session_id: str, *, deps: FormalizationDeps) -> FormalizationStep
def elaborate_statement(session_id: str, *, deps: FormalizationDeps,
                        compiler: LeanCompiler) -> FormalizationStep

# db: FormalizationSessionsRepo, CompilerRunsRepo (narrow, PR-0 repo style)
```
Invariants: no code path/DB row can ever reach a `PROOF_*` `VerificationStatus`
(`migrations/0006_formalization.sql` CHECK constraint enforces this at the schema level, and
`tests/test_architecture_invariants.py` gets a formalization-package check mirroring the
Socratic one); generated Lean is untrusted and only ever executed inside the sandbox; human
confirmation of the interpretation is mandatory (never bypassed); cost cap exceeded before a
model call -> session `FAILED`, never silently retried; `assert_verification_evidence` and
`assert_transition` (PR-0) remain byte-identical (frozen-guard test).

## 5. Milestones (strict order; each ends green: pytest + ruff + mypy, committed)
- **F0 — Gate + scaffolding.** Commit this plan; copy ADR-030..035; migration 0006 (both
  tables, full CHECK constraint) + repos + round-trip tests; `FormalizationConfig` +
  `config.yaml` (`require_tool_execution: false` per ADR-032) with validation tests;
  `StatementElaborationEvidence` + `assert_statement_elaborated` in `domain/verification.py`;
  frozen-guard test pinning `assert_verification_evidence`'s source hash.
- **F1 — Interpretation + session start/confirm.** `NormalizedInterpretation`, prompt +
  parser; `lean.py` compiler-facing types only (no subprocess yet); `start_formalization` /
  `confirm_interpretation` with cost-cap-before-call -> `FAILED` (ADR-035), idempotent job
  creation, explicit-confirm-only (ADR-034).
- **F2 — Statement generation.** `GeneratedStatement`, prompt + parser (rejects a response
  with no `sorry` placeholder — statement-only, no attempted proof); `generate_statement`
  transitions `INTERPRETATION_CONFIRMED -> STATEMENT_GENERATED`.
- **F3 — Lean sandbox.** `SubprocessLeanCompiler` (timeout/memory/network per ADR-033),
  `FakeLeanCompiler` for deterministic tests, toolchain-absent refusal.
- **F4 — Elaboration.** `elaborate_statement` wires the sandbox to
  `assert_statement_elaborated`; `STATEMENT_GENERATED -> STATEMENT_ELABORATED | FAILED`.
- **F5 — CLI.** `paper-rag formalize start|confirm|generate|elaborate|show`, explicit
  confirm-with-edit UX (ADR-034).
- **F6 — Telemetry/report.** Session outcome counts, elaboration success rate, cost per
  session.
- **F7 — Hardening + delivery.** Architecture-invariant additions, delivery note, handoff.

## 6. Q. Open parameters — owner answered before F1
- **Q1 (toolchain):** Lean 4 via `elan`, Mathlib pinned; `toolchain_id` = `lean-toolchain` +
  hash of `lake-manifest.json`. **Decided.**
- **Q2 (tool-execution requirement):** Lean as a deterministic separate step; relax
  `require_tool_execution` to `false` for `formalization` (ADR-032, departs spec §7 for this
  task only). **Decided.**
- **Q3 (sandbox limits):** timeout 60s, memory cap 4GB, no network, subprocess rlimits,
  `max_cost_per_session_usd` 1.00. **Decided.**
- **Q4 (confirmation UX):** explicit CLI confirm with optional edit; never auto-confirm.
  **Decided.**

## 7. Pattern note for later PRs
Proof generation/search and `PROOF_*` states remain out of scope until a later PR extends this
engine; `formalization_sessions`/`compiler_runs` and the frozen-interpretation pattern are the
template. ADR numbering for the next PR starts at ADR-036.
