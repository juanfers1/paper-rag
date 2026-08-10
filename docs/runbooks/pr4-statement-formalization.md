# PR-4 runbook — statement formalization and Lean elaboration

> **S06 update:** ADR-053 supersedes the host-process instructions and acceptance evidence retained
> later in this historical PR-4 runbook. Current production construction is OCI-only, never mounts
> the owner project, and remains S01-disabled until the reviewed exit-gate lift.

PR-4 turns an informal mathematical statement into a human-confirmed normalized interpretation,
generates a `sorry`-bodied Lean declaration, and checks that the declaration elaborates in a
pinned, owner-provisioned Lean 4 + Mathlib project. The terminal success state for this workflow is
`STATEMENT_ELABORATED`. It means the statement type-checks; it does **not** mean a proof was
generated, audited, or verified.

The workflow is deliberately command-based and explicit:

```text
DRAFT -> INTERPRETATION_PROPOSED -> INTERPRETATION_CONFIRMED
      -> STATEMENT_GENERATED -> STATEMENT_ELABORATED | FAILED
```

`FAILED` is terminal. Fix configuration, prompt, provider, or toolchain problems and start a new
session rather than mutating or silently retrying a failed one.

## 1. Prepare the checkout and database

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
paper-rag db migrate
paper-rag config validate
```

Migration `0006_formalization.sql` creates local `formalization_sessions` and `compiler_runs`
tables. The session-status constraint contains no `PROOF_*` value.

The two model calls (interpretation and statement generation) use the configured `formalization`
task. Provider calls follow the existing retention, routing, provenance, and cost policies.
Compilation is a separate deterministic step and never gives a model tool access.

## 2. Provision and pin Lean outside paper-rag

The owner must provision an existing Lake project with Mathlib before real elaboration. PR-4 does
not install Lean, run `elan` installers, fetch dependencies, or select a newer toolchain. The
project must contain:

- `lean-toolchain`, whose trimmed content exactly matches `formalization.lean_toolchain`;
- `lake-manifest.json`, pinning the dependency graph;
- a built/usable Mathlib environment;
- a `lake` executable available on `PATH`.

Configure the project path:

```yaml
formalization:
  lean_toolchain: "leanprover/lean4:v4.25.0"
  lean_project_dir: /absolute/path/to/pinned-mathlib-project
  lean_oci_image: ghcr.io/OWNER/IMAGE@sha256:FULL_64_HEX_DIGEST
  lean_oci_runtime: docker
  elab_timeout_s: 60
  memory_cap_gb: 4
  network_disabled: true
  refuse_if_toolchain_absent: true
  max_cost_per_session_usd: 1.00
  auto_confirm_interpretation: false
```

A relative `lean_project_dir` is resolved relative to `config.yaml` by the CLI. Under ADR-053 the
directory is read only for provenance and is never mounted into execution. The recorded
`toolchain_id` combines the `lean-toolchain` content, a hash of `lake-manifest.json`, and the full
OCI image digest. The image must already exist locally and provide the fixed compile/audit
entrypoints; mutable tags, implicit pulls, missing pins, and host fallback are refused.

## 3. Start and inspect an interpretation

```bash
paper-rag formalize start \
  "Every finite subgroup of a field's multiplicative group is cyclic."
```

The command creates a session, calls the configured provider once, and prints the proposed
`NormalizedInterpretation`: informal statement, hypotheses, conclusion, and mathematical objects.
It never confirms automatically.

Inspect persisted state without making a provider or compiler call:

```bash
paper-rag formalize show SESSION_ID
```

## 4. Confirm exactly, or confirm with a human edit

Accept the proposal unchanged:

```bash
paper-rag formalize confirm SESSION_ID
```

Or create a JSON file with the full replacement interpretation:

```json
{
  "informal_statement": "Every finite subgroup of a field's units is cyclic.",
  "hypotheses": ["F is a field", "G is a finite subgroup of Fˣ"],
  "conclusion": "G is cyclic",
  "math_objects": ["field", "unit group", "finite subgroup"]
}
```

Then confirm the edited version explicitly:

```bash
paper-rag formalize confirm SESSION_ID --edit interpretation.json
```

The edit is validated before persistence. Confirming twice or generating before confirmation fails
without a provider call.

## 5. Generate the candidate Lean statement

```bash
paper-rag formalize generate SESSION_ID
```

The second and final model call receives only the confirmed interpretation. Its response must be a
single Lean declaration with a `sorry` placeholder. A proof body is rejected at this stage because
PR-4 formalizes only the statement. The accepted source is persisted with its declaration name and
the session enters `STATEMENT_GENERATED`.

The USD session cap is checked before both model calls. Exceeding it records `FAILED` and makes no
new provider call. Unknown prices remain labeled unknown; no cost is invented.

## 6. Elaborate in the sandbox

```bash
paper-rag formalize elaborate SESSION_ID
```

The engine hashes the exact persisted Lean source, resolves the pinned toolchain identity, creates
a no-provider elaboration job, and invokes the sandbox compiler. The compiler:

- writes a unique scratch file inside the configured Lake project and always removes it;
- appends a `#print axioms` harness only for traceability, outside the submitted-source hash;
- runs `lake env lean` with a minimal environment;
- applies the configured wall-clock timeout, CPU/memory limits, and outbound-network isolation;
- persists exit code, timeout, target existence, goals, axioms, output, duration, and both hashes.

The evidence row is persisted before the verification guard runs. Only exit code 0, no timeout, an
existing target declaration, and equal submitted/compiled hashes permit
`STATEMENT_ELABORATED`. Seeing `sorryAx` is expected for the statement placeholder and is not a
PR-4 failure; PR-6 proof verification will require a closed, audited proof and reject `sorryAx`.

On macOS, address-space memory limits are best effort and the compiler logs that limitation. The
timeout, CPU backstop, toolchain identity, and refusal behavior still apply.

## 7. Inspect evidence and telemetry

```bash
paper-rag formalize show SESSION_ID
paper-rag formalize report --output reports/formalization.md
```

`show` prints the frozen interpretation, generated source, terminal status, toolchain identity,
failure details, and compiler-run history. `report` gives session outcome counts, elaboration
attempts/success rate, compiler-evidence count, failure codes, and per-session known/unknown cost.
It is descriptive and never changes prompts, policy, or verification gates.

## 8. Real acceptance run

Before merging PR-4, the owner should run one complete real session against the provisioned pinned
project:

```bash
paper-rag config validate
paper-rag formalize start "A small statement supported by the pinned Mathlib project."
paper-rag formalize confirm SESSION_ID
paper-rag formalize generate SESSION_ID
paper-rag formalize elaborate SESSION_ID
paper-rag formalize show SESSION_ID
```

Acceptance requires `STATEMENT_ELABORATED`, one `compiler_runs` row with exit code 0 and matching
hashes, a recorded toolchain ID, and no `PROOF_*` state. Record any real Lean-output parser tweak as
a tested fix before merge.

### Recorded PR-4 acceptance (2026-07-20)

The merge-gate run used an owner-provisioned project outside this repository at
`/Users/juanfers1/.local/share/paper-rag/pr4_acceptance_v425`, pinned to Lean and Mathlib
`v4.25.0`. Deterministic provider responses isolated the compiler acceptance from API credentials;
the normal policy, job, session, and persistence paths still executed twice before the real
`SubprocessLeanCompiler` ran.

The persisted state path ended at `STATEMENT_ELABORATED`. The single compiler row recorded exit
code 0, no timeout, target declaration present, zero unsolved goals, matching submitted/compiled
hashes, `sorryAx`, and toolchain ID `leanprover/lean4:v4.25.0#498dcc179943`. Actual Lean output was:

```text
'paper_rag_full_acceptance' depends on axioms: [sorryAx]
```

The existing parser handled this output without a code change. macOS selected
`/usr/bin/sandbox-exec` with the deny-network profile; its address-space memory cap remains best
effort as documented.

## 9. Troubleshooting

- `LeanProjectNotConfigured`: set `formalization.lean_project_dir`, then start a new session.
- `LeanToolchainError`: check both pin files, the configured version, the Mathlib build, and `lake`
  on `PATH`; no fallback is permitted.
- `StatementElaborationFailed`: inspect `formalize show`; compiler output and evidence are retained.
- `compilation timed out`: simplify/correct the declaration or review the explicit timeout; never
  bypass the sandbox for diagnosis with generated source.
- `compiled_source_hash != submitted_source_hash`: treat this as a hard provenance failure.
- `SessionCostCapExceeded`: raise the configured cap deliberately and start a new session.
- malformed interpretation or statement: inspect the corresponding job/prompt and start a new
  session after correcting the cause; there is no silent retry.

## 10. Verify the checkout

```bash
pytest
ruff check .
ruff format --check .
mypy
paper-rag formalize --help
paper-rag formalize start --help
paper-rag formalize confirm --help
paper-rag formalize generate --help
paper-rag formalize elaborate --help
paper-rag formalize show --help
paper-rag formalize report --help
```

The default suite uses fake providers and compilers, is network-free, and does not claim the real
Lean acceptance described in §8.
