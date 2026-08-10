# Hardening card S05 — Fail-closed proof-audit evidence

**Card:** S05 from `docs/plans/forensic-remediation-roadmap.md`.
**Branch:** `agent/s05-fail-closed-proof-audit`, from owner-merged PR #21.
**Scope authority:** roadmap S05 and ADR-052. This card defines the audit contract and gate; S06
builds its real confined producer.

## Entry gate and reproduced defect

S01 and S03 are owner-merged and PR #21 completed S04 before this branch. The pre-S05 parser
returned `[]` both for an explicit empty axiom report and for no report at all. Proof search then
constructed verification evidence from that diagnostic value. Exit 0, zero goals, and a matching
source hash could therefore make missing or forged transcript evidence look clean.

Red-first tests cover missing, malformed, duplicate, conflicting, and truncated audit results;
wrong declaration/source/artifact/toolchain/compiler-attempt/audit-attempt bindings; `sorryAx` and
non-allowlisted axioms; clean transcript decoys; initial and candidate success; exact-step
persistence; and migration of historical runs.

## Implementation

- Add the out-of-band `ProofAuditResult` and versioned `ProofAuditEnvelope` domain contract.
- Require one `complete`, schema-valid envelope and exact equality with independently carried
  compiler evidence before proof-search success.
- Revalidate prebuilt envelope instances, accept only JSON-safe raw envelope values, and require
  lowercase 64-hex SHA-256 source/artifact identities.
- Keep parsed stdout/stderr and `transitive_axioms_json` diagnostic-only.
- Give every compiler result explicit compiler/artifact identity. Trusted test fakes may produce a
  bound audit; untrusted/default fakes and the host subprocess compiler report `incomplete`.
- Carry the audit contract through proof-search steps and bind success to the exact final step.
- Reject zero or multiple matching compiler steps and bind persistence directly to the row id
  returned for the unique inserted success step, including across same-job retries.
- Persist the raw structured result plus independently queryable attempt, target, source,
  artifact, and toolchain fields atomically with the source/job update.
- Add append-only migration 0007; historical rows remain `incomplete` with null audit fields.
- Preserve the allowlist, `sorryAx` rejection, frozen declaration, honest “Goals closed” label,
  and the ban on persisted `PROOF_*` states.

## Numbering correction

The roadmap originally reserved ADR-043 for S05 and ADR-044 for S06. Those identifiers were later
accepted for S07 and S04. Existing ADRs are immutable history, while ADR-045–051 remain reserved
for later roadmap cards. S05 therefore uses the next unused number, ADR-052, and S06 is reassigned
ADR-053. The roadmap reservation table and both card texts are corrected without implementing S06.

## Merge gate

- Focused verification, proof-search, sandbox, migration, and persistence suites green.
- Full pytest plus security/concurrency marker groups green with only documented platform skips.
- Mypy and Ruff check/format green.
- Frozen dependency, `pip check`, exception validation, and advisory scan green.
- Exact live PR-head CI green before independent review; the owner merges only after approval.

## Non-goals

No S06 container/runtime implementation, host-execution enablement, proof-search algorithm or
proposition changes, `PROOF_*` state migration, or S08+ work.

## Local validation

Validated from a fresh Python 3.12 environment installed with `--require-hashes` from the merged
macOS lock, followed by editable `--no-deps --no-build-isolation` installation:

- full suite: 644 collected / 641 passed / 3 documented platform skips;
- security group: 180 selected / 179 passed / 1 platform skip;
- concurrency group: 15 selected / 14 passed / 1 platform skip;
- mypy clean over 89 source files; Ruff check and format clean over 148 files;
- macOS lock: 159 pinned requirements, all hashed; `pip check` clean;
- advisory exceptions valid; `pip-audit`: no known vulnerabilities, one reviewed ignore.

Linux frozen-install and exact-live-head CI remain the authoritative remote merge gate.
