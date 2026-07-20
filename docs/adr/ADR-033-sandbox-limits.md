# ADR-033 — Sandbox: timeout, memory, network isolation

Status: accepted (PR-4)

Every compiler invocation runs as a subprocess under the following owner-set limits (§Q3):

- **Timeout:** hard wall-clock limit `elab_timeout_s` (default 60s), enforced by the calling
  process via `subprocess` + `SIGKILL` on expiry. A timed-out run is recorded
  (`timed_out=true`) and never treated as a compiler exit code of 0.
- **Memory:** best-effort cap `memory_cap_gb` (default 4), applied via `resource.setrlimit`
  before exec. Address-space/data-segment rlimits are the primary mechanism; on platforms that
  reject process-wide memory rlimits (observed on macOS, where `setrlimit(RLIMIT_AS/DATA, ...)`
  raises `current limit exceeds maximum limit`), the cap degrades to a logged warning rather
  than silently doing nothing — Linux enforcement via `RLIMIT_AS`/cgroups is exact.
- **Network:** outbound network is denied. On macOS this uses `sandbox-exec` with a
  deny-network profile; on Linux, namespace isolation (`unshare --net`) where available. A
  CPU-time rlimit (`RLIMIT_CPU`) is always applied regardless of platform as a backstop that
  degrades gracefully rather than depending on any single OS-specific mechanism.
- **Cost:** `max_cost_per_session_usd` (default 1.00) bounds the two model calls per session
  (interpretation proposal + statement generation). Compilation itself makes no model call and
  has no direct USD cost; it is bounded only by the timeout/memory limits above.

The child process receives a minimal, fixed environment (only `HOME` and a `PATH` restricted to
the pinned toolchain's `bin` directory plus the standard system directories needed for the
shell to resolve coreutils) — never the parent process's full environment.
