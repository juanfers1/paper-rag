# PR-4 delivery note

## Summary

PR-4 delivers the statement-formalization half of the formal-verification arc: an informal claim
is normalized by a provider, explicitly confirmed or edited by a human, converted into a
`sorry`-bodied Lean declaration, and elaborated by a deterministic sandbox against an
owner-provisioned, pinned Lean 4 + Mathlib project. Successful sessions stop at
`STATEMENT_ELABORATED`; the package and database cannot represent a PR-4 `PROOF_*` outcome.

The implemented state path is:

```text
DRAFT -> INTERPRETATION_PROPOSED -> INTERPRETATION_CONFIRMED
      -> STATEMENT_GENERATED -> STATEMENT_ELABORATED | FAILED
```

The architecture preserves these boundaries:

- explicit human confirmation is mandatory and cannot be auto-enabled by configuration;
- statement generation accepts only a declaration with `sorry`, not a generated proof;
- Lean is a deterministic engine step, never a model tool call;
- untrusted Lean process execution is confined to `formalization/sandbox.py`;
- toolchain identity binds `lean-toolchain` content to a `lake-manifest.json` hash;
- missing/mismatched toolchains are refused; there is no unknown-version fallback;
- timeout, CPU/memory limits, network isolation, a minimal environment, process-group kill, and
  scratch cleanup wrap every real compiler invocation;
- compiler evidence is persisted before `assert_statement_elaborated` decides the transition;
- `submitted_source_hash = stable_hash(statement.lean_source)` and must equal the compiler result;
- statement elaboration deliberately does not reject `sorryAx`; proof closure and axiom audit are
  PR-6 responsibilities;
- the PR-0 proof-verification guard remains source-hash frozen and byte-identical;
- model-call costs are capped at USD 1.00 per session by default; compilation makes no provider
  call and is represented by a trace job with `provider_call_skipped=true`.

The operator surface is complete for PR-4:

```text
paper-rag formalize start|confirm|generate|elaborate|show|report
```

`confirm --edit` validates a complete human replacement interpretation. `show` exposes persisted
state and compiler history without triggering work. `report` renders outcome counts, elaboration
success rate, compiler-evidence rows, failure codes, and known/unknown cost per session.

## Scope boundaries

Not implemented: proof generation, proof repair/search, unsolved-goal closure, `sorryAx` rejection,
axiom allowlisting/audit, `PROOF_GENERATED` through `PROOF_VERIFIED`, or Lean-to-mathematics proof
explanation. Those belong to PR-6. PR-5 remains the thin GUI/private-collections/query-mode
milestone. Concepts/discovery and arXiv/Semantic Scholar remain deferred PR-1.5 work.

PR-4 also does not install `elan`, create a Lake project, fetch Mathlib, update a toolchain, or run
generated source outside the sandbox. Host provisioning is intentionally an owner operation.

## Planner sign-off

`FormalizationConfig.lean_project_dir: Path | None = None` is the one additive interface beyond the
frozen F0 surface. It gives the CLI and sandbox a validated location for the owner-provisioned Lake
project while preserving compatibility (`None` by default). The planner explicitly accepted this
addition during the F4–F7 review.

## Main files modified

- `docs/plans/pr4-plan.md` and `docs/plans/pr4-f3-plan.md` — accepted milestone/interface plan.
- `docs/adr/ADR-030*` through `ADR-035*` — pinning, interpretation, deterministic Lean step,
  sandbox, confirmation, and cost-cap decisions.
- `migrations/0006_formalization.sql` — session/compiler evidence tables with non-`PROOF_*` status
  constraint.
- `src/paper_rag/config/schema.py` and `config.yaml` — formalization task and validated safety/cost
  defaults, including the additive project path.
- `src/paper_rag/db/repos.py` — narrow formalization-session and compiler-run repositories.
- `src/paper_rag/domain/verification.py` — statement-elaboration evidence/guard, separate from the
  frozen proof-verification evidence.
- `src/paper_rag/formalization/interpretation.py` and `statements.py` — versioned prompts and strict
  fenced-response parsers.
- `src/paper_rag/formalization/lean.py` and `sandbox.py` — compiler protocol, deterministic fake,
  pinned real compiler, limits, output parsing, and cleanup.
- `src/paper_rag/formalization/engine.py` — state transitions, provider jobs/cap, compile trace,
  evidence persistence, hash binding, and fail-closed outcomes.
- `src/paper_rag/formalization/telemetry.py` — outcomes, elaboration, failure, evidence, and cost
  report.
- `src/paper_rag/cli.py` — full `formalize` command group and relative project-path resolution.
- `docs/runbooks/pr4-statement-formalization.md` — first-run, operation, acceptance, and
  troubleshooting procedure.
- `tests/test_formalization_*`, `test_lean_sandbox.py`, `test_verification*.py`, `test_cli.py`,
  `test_db.py`, and `test_architecture_invariants.py` — contract, state, safety, evidence, telemetry,
  CLI, migration, and architecture coverage.

## Verification performed

Verified in `/Users/juanfers1/paper-rag` on Python 3.12.13:

```text
.venv/bin/python -m pytest
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/mypy
.venv/bin/pytest tests/test_formalization_engine.py tests/test_verification.py tests/test_lean_sandbox.py
.venv/bin/pytest tests/test_cli.py -k formalization
.venv/bin/pytest tests/test_formalization_telemetry.py tests/test_architecture_invariants.py
```

Final deterministic result:

- pytest: 298 passed, 1 skipped; the default suite is network-free;
- Ruff lint: passed;
- Ruff formatting: passed for 104 files;
- mypy: passed for 70 production source files;
- F4 fake-compiler state/evidence matrix: success, nonzero exit, timeout, hash mismatch, toolchain
  refusal, missing project, and invalid-state paths passed;
- F5 fake-transport CLI: start → edited confirm → generate → elaborate → show passed with exactly
  two provider calls and one compiler evidence row;
- F6 report: outcomes, attempt denominator, success rate, evidence rows, failure codes, exact/partial
  and unknown costs, empty state, CLI rendering, and file output passed;
- architecture: no direct provider clients, no PR-4 `PROOF_*` path, no proof-status SQL literal, and
  process execution confined to the sandbox passed;
- frozen PR-0 verification-guard source hashes passed;
- CI workflow runs pytest, Ruff lint/format, and mypy on pull requests.

Coverage percentage was not collected because the project has no coverage gate. Acceptance used
isolated pytest databases and fake provider/compiler transports; it did not mutate owner corpus
state or make a live provider call.

## Real Lean acceptance and remaining risks

The required real Lean acceptance was completed on 2026-07-20 on macOS arm64. Elan provisioned the
exact `leanprover/lean4:v4.25.0` toolchain without modifying shell startup files. An external Lake
project at `/Users/juanfers1/.local/share/paper-rag/pr4_acceptance_v425` pinned Mathlib `v4.25.0`
(commit `1ccd71f89cbbd82ae7d097723ce1722ca7b01c33`) and its manifest. No machine-specific path was
committed to `config.yaml`.

The complete persisted engine path used deterministic provider responses for the interpretation
and statement calls, then the real `SubprocessLeanCompiler` for elaboration:

- states: `INTERPRETATION_PROPOSED` → `INTERPRETATION_CONFIRMED` → `STATEMENT_GENERATED` →
  `STATEMENT_ELABORATED`;
- provider calls: 2; compiler rows: 1;
- compiler exit code: 0; timeout: false; target present: true; unsolved goals: 0;
- submitted/compiled source hashes: equal;
- transitive axioms: `[sorryAx]`, expected for the statement placeholder;
- toolchain ID: `leanprover/lean4:v4.25.0#498dcc179943`;
- real compiler duration: 3,244 ms.

The real output included `'paper_rag_full_acceptance' depends on axioms: [sorryAx]`; the existing
`parse_lean_output` implementation parsed it correctly, so no parser fix was needed. The host
selected `/usr/bin/sandbox-exec` with the deny-network profile. Model responses were deterministic
because this machine has no configured provider credentials; provider transport behavior remains
covered by the existing registry and CLI tests, while this run specifically clears the external
Lean/compiler/parser/state-transition gate.

Additional reviewer risks:

- future Lean/Mathlib toolchain upgrades must repeat the real parser and sandbox acceptance rather
  than inheriting this `v4.25.0` result;
- macOS address-space memory limiting is best effort when the OS rejects `RLIMIT_AS`; timeout and
  CPU limits remain enforced, and the degradation is logged;
- OS network isolation depends on `sandbox-exec` (macOS) or `unshare --net` (Linux); when unavailable
  the code logs the degradation and retains the CPU backstop, so acceptance should confirm the
  selected mechanism;
- formalization session-job lookup and telemetry currently scan all `formalization` jobs; this is
  acceptable at v0 scale and backlogged for an index/dedicated lookup;
- local statement, interpretation, generated source, compiler stdout/stderr, and evidence inherit
  the workstation database and filesystem security/backup posture;
- unknown model pricing or missing token usage remains explicitly unknown, so the USD cap cannot
  claim precision for those calls.

## Next PR recommended

```text
PR-5 — Thin GUI, private collections, and query mode
```

PR-6 remains the formal-verification finish line: proof formalization F2, repair, axiom audit,
`PROOF_VERIFIED`, and Lean-to-mathematics explanation.
