# ADR-045 — Fenced generation execution and retention-bound replay

Status: accepted for S09A

## Context

The original `jobs` table made `(task_name, idempotency_key)` globally unique and represented
execution with a mutable `running|succeeded|failed|paused` status. It could not distinguish two
projects, two durable user actions, a worker that had not sent anything, or a worker that may have
sent a remote request before crashing. A restarted process could therefore duplicate work whose
remote outcome was unknown, while a stale process could still persist a response after another
worker took ownership.

Generation output also had no generic local replay artifact. `provider_calls` is deliberately
telemetry, not content storage; putting responses there would mix retention domains and expose
content to operational queries. Creating a conversation message before execution succeeds would
publish an output that has not passed the ownership/fencing boundary.

## Decision

Migration `0008_job_execution_leases.sql` rebuilds only `jobs`; migrations `0001`–`0007` remain
byte-identical. Job identity is now the explicit tuple
`(project_id, task_name, action_scope, action_id, idempotency_key)`. Typed `session_scope` and
`session_id` columns support indexed session queries without scanning `metadata_json`. Canonical
input, configuration, model, and source hashes are immutable claim inputs. Reusing an identity
with any different binding is an error, not a cache miss.

Each acquired lease appends one `job_execution_attempts` row and increments both the attempt
number and fencing token on `jobs`. Claim, renewal, transition, rejection, and completion are
compare-and-set writes inside SQLite transactions. The current lease owner, unexpired deadline,
and fencing token must all match. The attempts ledger is durable evidence; reclamation never
rewrites or deletes an earlier attempt.

Execution states have precise recovery meaning:

- `pending`: no owner and no send; claimable.
- `leased`: owned, but transport has not started. An expired lease is safely fenced and reclaimed.
- `in_flight`: transport may have received the request. Expiry becomes `indeterminate`, never an
  automatic retry.
- `indeterminate`: a remote side effect may exist; only an explicit later action/retry may proceed.
- `succeeded`: one live, hash-bound result was atomically committed by the active attempt.
- `rejected`: work ended before transport under the active fence.
- `result_purged`: execution succeeded historically, but retention deletion removed replayability.

Every historical job is migrated to `indeterminate`. This is intentionally conservative: old rows
have no attempt evidence and no generic result artifact, even if their legacy status says
`succeeded`.

`generation_results` is a bounded local artifact, not chat state or provider telemetry. It is
bound by foreign key to the exact `(job, attempt_number, fencing_token)`, repeats the four hashes
and retention owner, and is admitted by a database trigger only while that attempt is active and
the bindings equal the job. The repository commits the result, marks the attempt succeeded, and
marks the job succeeded in one writer transaction. Content is limited to 1 MiB and metadata to 64
KiB at both the repository and database boundaries.

Retention ownership is explicit (`retention_owner_kind`, `retention_owner_id`). Results are never
looked up across owners. Purging an owner tombstones content, its content hash, and metadata, then
changes the completed job to `result_purged` in the same transaction. A tombstoned job cannot
promise replay and cannot regenerate automatically. An identical prompt under a different durable
action has a different job identity and will require the later S10 approval flow.

## Consequences

- Thirty-two simultaneous claims serialize at SQLite's writer boundary and yield one active
  lease, not thirty-two transports.
- A pre-send crash is recoverable after lease expiry; a post-send crash is not guessed away.
- Stale workers cannot renew, transition, reject, or commit after fencing.
- Job/session/action queries use indexed typed columns rather than conventionally shaped JSON.
- Historical successful jobs are not replayable through the new mechanism.
- The current generation paths continue using their legacy synchronous job methods in S09A.
  Provider claim/single-flight/replay wiring is deliberately S09B.

## Alternatives rejected

- **Keep global idempotency and prefix the string in application code.** The schema would still lie
  about identity and raw SQL/new callers could recreate cross-project collisions.
- **Store only the latest attempt on `jobs`.** Fencing history would disappear, and provider calls
  could not later bind to durable attempts.
- **Reclaim expired `in_flight` work.** A provider may have accepted the request; automatic retry
  can duplicate cost or side effects.
- **Store response content in `provider_calls`.** Telemetry retention and access patterns are not
  content retention, and operational records must remain content-free.
- **Delete result rows silently.** A completed job would falsely advertise replayable output.

## Follow-up boundary

S09B may require a valid fenced claim before provider transport, bind provider-call rows to the
attempt, join concurrent callers, and replay only live same-action results. S10 owns approval and
budget reservations. S14A owns conversations and messages. None of those behaviors are enabled by
this ADR.
