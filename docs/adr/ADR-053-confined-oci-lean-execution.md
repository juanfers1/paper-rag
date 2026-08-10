# ADR-053 — Confined OCI Lean execution and trusted artifact audit

Status: accepted (S06)

Supersedes: ADR-033's host-process execution assumptions. ADR-033 remains historical evidence of
the prior design; its host runner is removed rather than retained as a fallback.

## Context

ADR-033 called a host subprocess with rlimits and optional network namespaces a sandbox. The
process still ran as the owner, could reach owner files and process state, inherited a usable host
toolchain/project, and degraded when an OS isolation mechanism was absent. S01 therefore disabled
real Lean execution. S05 separately established that proof success requires one structured audit
bound to an exact source, artifact, toolchain, compiler attempt, and audit attempt.

S06 must supply the real execution boundary and audit producer without mounting the owner project
or trusting candidate-visible stdout. The accepted S02B and S07 work already provides canonical
owner paths and request-scoped persistence; neither makes hostile code safe on the host.

## Decision

Production has one real implementation: `OciLeanCompiler` over the Docker-compatible
`DockerOciExecutionBackend`. There is no host Lean compiler, `unshare`/`sandbox-exec` fallback, or
alternate runtime path. Runtime or image absence is an error before candidate execution.

The operator provisions an image out of band and configures it only as `repository@sha256:<64
lowercase hex>`. Mutable tags and implicit pulls are rejected. The Docker CLI is forced to the
standard local Unix socket with no inherited Docker context, host configuration, or proxy
environment. The image contract contains its pinned Lake/Lean dependency closure and two fixed
trusted entrypoints:

- `/opt/paper-rag/bin/compile SOURCE ARTIFACT` compiles the generated source to one artifact;
- `/opt/paper-rag/bin/audit ARTIFACT TARGET` reads the stopped artifact and emits exactly one JSON
  object containing `target_declaration` and an explicit `transitive_axioms` list.

The owner project's `lean-toolchain` and `lake-manifest.json` are read only for provenance and are
never mounted. The recorded toolchain identity combines that manifest identity with the complete
OCI image digest. Image-contained dependencies are the selected S06 dependency strategy; no owner
dependency closure is staged or mounted.

Each compile attempt creates a private staging directory containing exactly generated source, one
pre-created artifact file, and a hash manifest. Only the source file is mounted read-only and only
the artifact file is writable. After compilation, the host bounds and hashes the artifact, copies
its bytes into a different private audit stage, and mounts that copy read-only into a separate
container. The audit container cannot see compile stdout or the owner project. Strict trusted host
post-processing creates the S05 envelope from the audit JSON and independently known hashes and
attempt IDs. Missing, malformed, conflicting, duplicate/trailing, truncated, timed-out, cancelled,
or nonzero audit output is never complete.

Every container is created with:

- no network, a read-only root, numeric non-root UID/GID 65532, all capabilities dropped, and
  `no-new-privileges`;
- an empty 1 MiB synthetic home and a no-exec 256 MiB-or-lower scratch tmpfs;
- at most 64 PIDs, 256 file descriptors, one CPU, one shared 60-second compile-plus-audit wall
  deadline, and 4 GiB memory;
- one combined 4 MiB-or-lower captured-output budget across compile and audit;
- no inherited host environment, owner path, `.env`, database, PDF, repository metadata, home, or
  Docker socket; and
- a unique label plus unconditional kill/remove cleanup. Timeout or cancellation kills the whole
  container cgroup and produces a non-success result.

The S01 `real_lean_execution` field remains `Literal[False]` in this card. The S02B/S05/S06/S07
exit chain becomes eligible only after S06 is independently approved and merged; lifting the gate
is a separate explicit reviewed change.

## Required evidence

A distinct, non-optional Linux `sandbox-e2e` CI job builds a canary image from a digest-pinned
base and runs the production Docker orchestrator. The fixture is intentionally not represented as
a Lean image: it behaves as hostile code to prove filesystem, network, identity, PID, scratch,
output, timeout, cancellation, and cleanup controls. Deterministic unit tests separately prove the
compile/audit protocol and S05 bindings. The workflow contract is parsed by the unconditional test
job so deleting the sandbox job cannot become a false green.

## Consequences

- Host/project sentinel reads and writes are impossible by construction because no owner directory
  is mounted.
- Candidate stdout remains diagnostic and cannot manufacture a structured audit.
- Operators must build/pull and review a contract-compatible digest-pinned image before enabling
  the capability; paper-rag will not fetch it.
- Existing deterministic `FakeLeanCompiler` tests remain available without Docker.
- No `PROOF_*` state migration, alternate runtime, or owner-project bind mount is introduced.

## Alternatives rejected

- **Keep ADR-033 as fallback.** Any fallback restores owner filesystem and process authority.
- **Mount the owner project read-only.** Read-only still exposes secrets and unrelated source.
- **Run compile and `#print axioms` in one candidate-visible stream.** Candidate output can forge,
  omit, duplicate, or truncate that channel.
- **Use a mutable image tag or pull on demand.** Execution identity and reproducibility would be
  network- and registry-state-dependent.
- **Treat the CI canary as the production Lean image.** The canary validates confinement; operators
  remain responsible for the reviewed Lean/toolchain image contract.

## Rollback

Reverting S06 may restore only the S01 refusal, not the removed host runner. Persisted S05 evidence
remains valid because it is bound to its exact artifact/toolchain/image identity. No migration is
added by S06.
