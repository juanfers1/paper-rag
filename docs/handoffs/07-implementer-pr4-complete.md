# Handoff 07 — PR-4 implementation and real Lean acceptance complete

Branch: `pr-4`, based on merged PR-3 commit `9cbe103`.

GitHub: project PR-4 is GitHub pull request #5.

Milestone commits:

- `dc3711f` — F0 plan, ADR-030..035, migration/repositories, config, and elaboration guard;
- `e5a4c75` — F1 normalized interpretation and explicit session start/confirm;
- `b3ab74a` — F2 `sorry`-bodied statement generation;
- `79b281e` — fenced-response tolerance fix for interpretation/statement parsers;
- `3d8f7fb` — F3 pinned, sandboxed Lean compiler and deterministic fake;
- `39f1f2d` — F4 compiler wiring, evidence persistence, hash seam, and guarded transition;
- `ed00656` — F5 `formalize start|confirm|generate|elaborate|show` CLI;
- `d983fc4` — F6 outcome/elaboration/failure/cost telemetry and report command;
- this handoff commit — F7 architecture hardening, runbook, delivery note, backlog, and handoff.

The detailed changed-file summary, commands, deterministic results, limitations, and next-PR
recommendation are in [`docs/delivery/pr4-delivery.md`](../delivery/pr4-delivery.md). The complete
operator and real-acceptance workflow is in
[`docs/runbooks/pr4-statement-formalization.md`](../runbooks/pr4-statement-formalization.md).

## Deterministic acceptance

Verified in `/Users/juanfers1/paper-rag` on Python 3.12.13:

- pytest: 298 passed, 1 skipped; default suite network-free;
- `ruff check .`: passed;
- `ruff format --check .`: passed for 104 files;
- mypy: passed for 70 production source files;
- fake-compiler engine matrix and full fake-transport CLI statement workflow: passed;
- telemetry/report rendering and output: passed;
- process execution confined to `formalization/sandbox.py`: passed;
- formalization package and schema cannot produce/persist a PR-4 `PROOF_*` state: passed;
- PR-0 proof-verification guard source hashes: unchanged and passed.

Real acceptance on 2026-07-20 used Lean and Mathlib `v4.25.0` in an owner-provisioned external
project. A complete persisted session reached `STATEMENT_ELABORATED` with two deterministic model
responses and one real sandbox compiler run. The compiler row recorded exit code 0, no timeout,
target present, zero unsolved goals, equal submitted/compiled hashes, `sorryAx`, and toolchain ID
`leanprover/lean4:v4.25.0#498dcc179943`. The actual `#print axioms` output matched the existing
parser, so no code correction was required. `/usr/bin/sandbox-exec` supplied the macOS deny-network
prefix; the documented best-effort memory warning remained visible.

## Delivered behavior

1. An informal statement becomes a validated `NormalizedInterpretation` through a policy-routed,
   cost-capped provider call.
2. A human must run `formalize confirm`; `--edit` accepts a complete validated JSON replacement.
   Configuration cannot enable auto-confirmation.
3. The confirmed interpretation becomes one Lean declaration containing `sorry`; proof bodies and
   malformed/fenced responses fail closed.
4. The engine binds the exact persisted source hash to a pinned toolchain ID, creates a no-provider
   job, invokes an injected sandbox compiler, and persists the complete result before gating state.
5. The real compiler refuses absent/mismatched pins and executes under timeout, CPU/memory limits,
   network isolation, minimal environment, process-group kill, and scratch cleanup.
6. Only clean statement evidence reaches `STATEMENT_ELABORATED`; timeout, nonzero exit, missing
   declaration, or hash mismatch reaches `FAILED` with auditable job/session evidence.
7. `sorryAx` is recorded but allowed for statement elaboration. No PR-4 code or schema path reaches
   proof generation, audit, or verification.
8. CLI commands cover start, explicit confirmation/edit, generation, elaboration, inspection, and
   descriptive reporting without source inspection.
9. Telemetry reports every session status, elaboration attempt/success rate, compiler evidence,
   failure codes, and exact/partial/unknown provider cost per session.

## Planner decisions/sign-off

The accepted ADR decisions are implemented: owner-provisioned pinned Lean/Mathlib, deterministic
Lean outside model tool execution, 60-second timeout, 4-GB memory cap, no network, hard refusal,
USD 1.00 session cap, and mandatory explicit confirmation.

The planner explicitly accepted the one additive interface during review:

```text
FormalizationConfig.lean_project_dir: Path | None = None
```

It is the only path by which the CLI can identify the owner-provisioned Lake project. It remains
optional and backward-compatible; the sandbox never installs or guesses a project.

## External merge gate: cleared

The runbook §8 evidence and interface sign-off are now recorded. No `PROOF_*` status or
proof-verification claim was produced. GitHub #5 can move from draft to ready for final planner
review.

## Reviewer focus

- `formalization/engine.py`: evidence is persisted before the guard; submitted hash comes from the
  persisted source; compile exceptions and dirty evidence fail the job/session.
- `formalization/sandbox.py`: exact toolchain comparison, network wrapper behavior on the review
  host, process-group timeout kill, minimal environment, output parsing, and scratch cleanup.
- `domain/verification.py`: `StatementElaborationEvidence` remains weaker and structurally separate
  from `VerificationEvidence`; the frozen proof guard is untouched.
- `migrations/0006_formalization.sql`: non-`PROOF_*` status check and compiler provenance fields.
- `cli.py`: relative project paths resolve against `config.yaml`; confirmation remains explicit;
  session collection routing is preserved.
- `telemetry.py`: attempt denominator comes from elaboration trace jobs, costs include only the
  session's successful provider calls, and unknown costs stay unknown.

Operational limitations and deferred work are recorded in the delivery note and backlog. PR-5 is
next; proof generation/repair/audit remains PR-6.
