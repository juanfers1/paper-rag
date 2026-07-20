# Handoff 07 — PR-4 implementation complete; real Lean acceptance pending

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

One additive interface needs explicit planner acceptance before merge:

```text
FormalizationConfig.lean_project_dir: Path | None = None
```

This is the only path by which the CLI can identify the owner-provisioned Lake project. It is
optional and backward-compatible; the sandbox never installs or guesses a project.

## External merge gate: real Lean acceptance

The real acceptance run is still pending because this host currently has no `elan`, `lake`, or
`lean` on `PATH`, committed `config.yaml` has no `lean_project_dir`, and the repository has no pin
files. No real result was fabricated.

Before merge, the owner should provision the pinned Mathlib project and run the runbook §8 flow.
Required evidence:

- one complete start → confirm → generate → elaborate session;
- final status `STATEMENT_ELABORATED`;
- one `compiler_runs` row with exit code 0, no timeout, target present, matching hashes, and the
  expected toolchain ID;
- validation of `parse_lean_output` against the real pinned Lean output;
- no `PROOF_*` status or proof-verification claim.

If real output requires parser adjustment, add a canned regression and rerun the full gate before
merge. Keep GitHub #5 as a draft until this evidence and the interface sign-off are recorded.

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
