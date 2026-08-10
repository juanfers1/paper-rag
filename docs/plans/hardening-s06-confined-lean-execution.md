# Hardening card S06 — Confined Lean execution

**Card:** S06 from `docs/plans/forensic-remediation-roadmap.md`.
**Branch:** `agent/s06-confined-lean-backend`, from owner-merged PR #22.
**Authority:** roadmap S06 and ADR-053. S08+ and proof-state work are out of scope.

## Entry and red-first defects

S02B, S05, and S07 are merged. The prior production seams still constructed
`SubprocessLeanCompiler`, whose rlimits and optional network prefix did not remove owner filesystem,
process, home, project, or secret authority. The host runner also emitted only S05-incomplete audit
evidence. Red-first S06 tests required an OCI protocol that did not yet exist and reproduced runtime
absence, prebuilt audit malformation, duplicate/trailing audit output, symlink staging, and resource
ceiling failures.

## Implementation

- Delete the host execution primitive and its public exports; only `formalization.oci` may launch
  the Docker CLI.
- Require one locally provisioned digest-pinned image and fixed compile/audit entrypoints. Force
  the standard local Unix daemon socket without inherited Docker context/proxy state. Never pull,
  invoke a shell, accept another runtime, or fall back to host Lean.
- Keep the owner project outside every container. Read its two pin files only to bind the existing
  manifest identity to the complete image digest.
- Stage one generated source file and one artifact file under a fresh private root. Verify exact
  entries and reject links/special files/escapes before mounting.
- Compile and audit in separate non-root, no-network, read-only containers. Hash and bound the
  stopped artifact before copying it into the distinct audit stage.
- Construct S05 evidence only from strict audit JSON plus host-known source/artifact/toolchain and
  attempt identities. Candidate-visible output remains diagnostic.
- Enforce the S06 hard ceilings in validated config and in Docker arguments: 64 PIDs, 4 MiB combined
  output, 256 MiB scratch, one shared 60-second compile-plus-audit deadline, 4 GiB, 256 file
  descriptors, and one CPU, all reducible but never increasable.
- Keep `capabilities.real_lean_execution` pinned false. Gate lifting follows only after this card is
  independently approved and owner-merged.

## Adversarial inventory

- owner-external and owner-project secret reads; project/source writes; host network connection;
- staging symlink/unapproved entry and mutable/missing image/runtime;
- PID exhaustion, scratch flood, stdout flood, timeout, cancellation, and surviving-container
  checks;
- malformed, duplicate-object, duplicate-key/trailing, conflicting, truncated, and candidate-stdout
  audit data;
- exact source/artifact/image/toolchain/compiler-attempt/audit-attempt binding; and
- persistence of timeout as a failed elaboration with a non-success compiler row.

## CI contract

The normal full/security/concurrency/type/format/dependency gates remain. A distinct required Linux
`sandbox-e2e` job installs from the frozen lock, builds the hostile canary fixture from a pinned
base, and runs only `sandbox_e2e`. The unconditional workflow-contract test verifies that job,
marker, environment sentinel, Dockerfile digest, and build step exist.

## Merge gate

- Host and owner-project canary hashes unchanged; secret occurrences and network connections zero.
- Staged files equal the approved manifest; links and owner paths never mount.
- PID/output/scratch/time/memory/file limits do not exceed their hard ceilings.
- Timeout/cancel leaves zero labelled containers or descendants and persists non-success.
- Only one complete artifact-bound audit can close goals; every missing/ambiguous malformed case
  fails closed.
- Runtime/image absence performs zero candidate launches and no host fallback.
- Exact live-head Linux CI, including `sandbox-e2e`, completed successfully.

## Non-goals

No `PROOF_*` persistence, remote RAG work, PDF work, alternate container runtime, mutable image
resolution, owner-project mount, ranking/UI redesign, or S08+ implementation.
