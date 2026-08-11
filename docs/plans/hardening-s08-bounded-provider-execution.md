# S08 — Bounded provider execution

**Status:** implementation complete; local and exact-head CI evidence must be recorded before
review. **Authority:** forensic-remediation roadmap S08 on accepted S01 + S07. S09+ is out of
scope.

## Threat and invariant

One logical generation previously crossed two uncontrolled boundaries: each SDK could retry
inside `generate()`, while `ProviderRegistry` retried again without an absolute deadline. Each
request also rebuilt SDK clients and HTTP pools, and simultaneous requests had no transport
backpressure. A configured three-attempt operation could therefore multiply sends, wait beyond
the caller's expectation, and exhaust GUI workers/sockets.

S08 establishes these invariants:

1. Both SDK constructors set `max_retries=0`; `RetryPolicy` is the only retry owner.
2. Every logical generation receives one monotonic deadline. Immediately before each send, the
   registry computes the remaining budget and clamps HTTPX connect/read/write/pool timeouts to it.
   Because those four HTTPX values are inactivity limits rather than a total wall limit, the
   hardened client's pinned HTTPCore network backend also registers the attempt's actual streams
   and closes only those streams when the absolute timer expires. Shared pools and unrelated
   concurrent requests remain open.
3. A retry/backoff starts only when the error is retryable, the application attempt limit permits
   it, cancellation has not been requested, and the backoff fits inside the remaining deadline.
4. Cancellation is cooperative at this synchronous transport boundary: an already-running,
   time-bounded send may finish, but no subsequent backoff or send begins.
5. Each constructed provider wrapper owns a bounded semaphore per task. Saturation returns the
   controlled `ProviderBusyError`; it does not queue without bound or consume a retry. A configured
   admission wait is itself clamped to the request's remaining deadline.
6. CLI and GUI registries reuse process-lifetime wrapped clients and their HTTP pools. Cache
   identity includes only provider construction/capability state, so task-budget variants reuse
   the same safe transports while execution-policy changes build a new set.
7. Retry logs and persisted control metadata contain types, attempt numbers, hashes, and timing
   policy only—never prompt content. Existing secret redaction remains authoritative for provider
   error messages.

## Configuration

`providers.<name>.execution` is validated with safe effective defaults: three application
attempts; a 60-second logical deadline; explicit connect/read/write/pool phase timeouts; four
concurrent sends per provider/task partition; and fail-fast acquisition. Operators may lower or
raise these values only inside the schema's finite ceilings. A request `timeout_s` may lower the
provider's logical deadline but cannot extend it.

The remote-RAG capability remains `Literal[False]`. Completing S08 does not enable egress; S09B
and S10 remain in the documented exit chain.

## Adversarial evidence required for merge

- A real loopback 429 endpoint sees exactly the configured application sends (three, never nine).
- Constructor spies prove both SDK retry counts are zero.
- An injected monotonic clock/sleeper proves remaining-budget clamping, terminal deadline
  behavior, and absence of late backoff.
- Event cancellation permits only the current bounded send.
- Two synchronized sends prove the per-task concurrency ceiling and controlled saturation, while
  the real `/healthz` endpoint remains responsive.
- A valid loopback response dripped byte-by-byte below the read-inactivity timeout is interrupted
  by the absolute deadline, providing a broad external wall-bound check without a tight timing
  assertion.
- Full frozen tests, security and concurrency groups, mypy, Ruff lint/format, lock verification,
  dependency consistency, advisory validation/audit, and exact-live-head CI must all pass.

## Explicit non-goals

No job lease/replay/idempotency redesign (S09A/S09B), approval or budget reservation (S10), async
worker lifecycle (S13), fallback-policy change, UI redesign, capability lift, or paid-provider call
is part of S08.
