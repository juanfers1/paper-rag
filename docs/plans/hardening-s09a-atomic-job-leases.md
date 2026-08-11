# S09A — Atomic job leases and generation-result artifacts

**Status:** implementation and frozen local gates complete; exact-head CI and independent review
remain.
**Authority:** forensic-remediation roadmap S09A on accepted S07 + S08. S09B+ is out of scope.

## Threat and invariant

The pre-S09 schema globally deduplicated task/key pairs and had no execution fence. It could not
prove which worker owned a send, whether an expired worker was safe to replace, or whether a
completed job still possessed a replayable result. S09A establishes the persistence boundary
before provider transports use it:

1. Job identity includes project, typed session, durable action/turn, and canonical input/config/
   model/source bindings.
2. Every claim appends an attempt and advances a monotonically increasing fence.
3. Only an unexpired active fence can renew, begin transport, reject pre-send, mark an ambiguous
   post-send outcome, or commit a result.
4. Only expired `leased` work is reclaimable. Expired `in_flight` work becomes `indeterminate`.
5. A result is bounded, local, exact-attempt/hash-bound, and owned by one retention owner.
6. Purge tombstones result content and marks the job non-replayable atomically.
7. Historical jobs fail closed as `indeterminate`; their legacy status is preserved only for
   compatibility and is not new replay evidence.

Lease times are trusted finite Unix-epoch seconds so they remain meaningful across processes and
restarts; one lease is capped at five minutes. Callers may inject the clock value for deterministic
tests, but user input never controls it.

## Implementation slices

- **Red-first:** add populated-upgrade, synchronized 32-claim, lease/fence/expiry, collision,
  artifact, and retention tests. The initial import fails because no S09A result repository exists.
- **Schema:** append migration `0008`; rebuild `jobs` to remove global uniqueness, add indexed typed
  scopes and execution state, append `job_execution_attempts`, and add `generation_results` with
  bounds, foreign keys, and an active-binding trigger.
- **Repositories:** add atomic claim/renew/in-flight/reject/indeterminate operations and atomic
  result commit/purge. Keep legacy `get_or_create` compatible with pre-0008 migration fixtures and
  current non-provider callers.
- **Evidence:** drive 32 independent SQLite connections through one barrier, verify one winner,
  exercise stale/fenced writes, migrate a populated previous schema including a referencing
  provider call, and run foreign-key/integrity checks.

## Merge gate

- 32 synchronized claimers produce one job, one active lease, and one first attempt.
- Expired pre-send work advances the fence; expired post-send work becomes indeterminate.
- No stale owner commits a result.
- Identical task/key values in two projects do not collide; binding mismatches reject.
- Purging one retention owner removes only its live replay and creates no implicit regeneration.
- Empty and populated `0001`–`0007` databases migrate with clean foreign-key/integrity checks.
- Full frozen tests, security and concurrency groups, mypy, Ruff, lock/dependency/advisory checks,
  exact-live-head CI, and independent review pass.

## Explicit non-goals

No provider registry claim/replay wiring (S09B), confirmation/budget receipts (S10), workers
(S13), conversations/messages (S14A), capability lift, remote send, or paid-provider call.

## Local evidence

Fresh Python 3.12 hashed-lock environment: full suite **664 passed, 6 platform/OCI skipped**;
security group **203 passed**; concurrency group **20 passed**; mypy clean over 91 source files;
Ruff check/format clean over 156 files. The macOS lock reports 159 pinned, fully hashed
requirements; dependency consistency and advisory-exception validation passed; `pip-audit` found
no known vulnerabilities with the one reviewed exception applied.
