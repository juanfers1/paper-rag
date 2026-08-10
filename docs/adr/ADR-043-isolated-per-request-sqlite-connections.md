# ADR-043 — Isolated per-request SQLite connections

Status: accepted (S07)

## Context

ADR-003 (`docs/adr/ADR-003-persistence.md`) says, in full, about connection configuration:

> Connections use `PRAGMA foreign_keys=ON` and WAL mode.

It says nothing about connection *lifecycle* -- who opens a connection, how long it lives, or
whether it may be shared across threads -- and nothing about `busy_timeout`. That gap was filled,
ad hoc, by `gui/app.py::_build_deps`: one `Database(db_path, check_same_thread=False)` is
constructed once at GUI process startup, `database.connect()` is called once, and the resulting
single `sqlite3.Connection` is stored inside the long-lived `GuiDeps` dataclass and reached by
every GUI route handler for the lifetime of the server process. `check_same_thread=False` was set
specifically so that FastAPI's worker threads (`starlette.concurrency.run_in_threadpool`) could
share this one connection object across concurrent requests. This is the "shared SQLite
transaction corruption" finding the forensic audit named
(`docs/plans/forensic-remediation-roadmap.md:149`) and independently confirmed
(`docs/work/engineer-trace.md:441`): concurrent requests sharing one connection object share its
implicit-transaction bookkeeping too, so an error and rollback triggered by one logical request's
own code can roll back a *different* concurrent request's already-issued, unrelated write, even
though that second request's own code never raised anything (reproduced deterministically,
without threads, in `tests/test_db_connection_factory.py::test_shared_singleton_connection_lets_an_unrelated_insert_be_rolled_back_by_someone_elses_failure`).
Separately, `busy_timeout` was never configured *explicitly* anywhere in the codebase; this is
currently masked by `sqlite3.connect()`'s own `timeout=5.0` default (equivalent to `PRAGMA
busy_timeout=5000`), so lock contention is not in fact unbounded today -- but the guarantee is
implicit and undocumented, not intentional, and this ADR makes it an explicit `PRAGMA` on every
connection instead (an earlier draft of this ADR overstated this half of the defect as "no bound
at all"; corrected here).

`core/vectorstore.py::VectorStore` compounds the same defect one layer down: its optional
`_FtsSink` (`ChunkFtsIndex`) is bound to a `sqlite3.Connection` at construction time, and
`_build_deps` bound it to the same process-lifetime singleton, so lexical-index writes went
through that one long-lived connection too, for the life of the server.

## Decision

A SQLite connection's lifetime must match one of exactly two scopes, never a third:

1. **One CLI invocation.** `cli.py::Runtime` already gets this right: one process, one command,
   one cached connection via `Database.connect()`, torn down when the process exits. This ADR
   does not change `Runtime` or `Database.connect()`'s caching contract.
2. **One HTTP request, or one explicit unit of work within it.** `Database` gains a connection
   *factory*: `new_connection()` always opens and configures a brand-new connection, and
   `connection()` is a context manager that opens one via `new_connection()`, yields it, and
   closes it in a `finally` block -- on normal return, on any raised exception, and on
   cancellation (`asyncio.CancelledError` is, to the interpreter, just another exception
   propagating through the `with` block, so no special-case handling is needed for it to close the
   connection correctly). `GuiDeps.request_connection()` is a thin delegate to
   `Database.connection()`; every GUI route handler that touches SQLite opens exactly one
   connection this way and threads it explicitly through every helper and `*_deps` builder it
   calls for the rest of that request -- including a read that only decides which
   collection/session a subsequent write applies to, and any trailing re-read used to render the
   response after a mutation. A whole logical request is the unit of work; it is never split
   across two different connections, and it is never the *same* connection as a different,
   concurrent request.

Every connection either scope produces is configured identically, in one place
(`Database._configure`): `row_factory = sqlite3.Row`, `PRAGMA foreign_keys=ON`, `PRAGMA
journal_mode=WAL`, `PRAGMA busy_timeout=<configured value, default 5000ms>`. No call site set
`busy_timeout` *explicitly* before this ADR; it was previously an accident of the driver's own
`timeout=5.0` default rather than a codified guarantee -- this ADR makes it explicit and puts it
in the one place every connection is built, so it cannot be silently dropped by a future call site
that constructs a raw connection differently.

`check_same_thread` reverts to its safe default (`True`) for the GUI's `Database` instance. Once
every request owns a private connection touched only by the thread that opened it, there is no
legitimate reason to disable this check; leaving it enabled means any future regression that tries
to share a connection across threads fails loudly and immediately instead of silently
reintroducing this exact defect.

`VectorStore.add_chunks` gains an optional per-call `fts: _FtsSink | None = None` parameter,
falling back to any constructor-bound sink only when no override is supplied. The GUI's
`VectorStore` is now built with `fts=None`; `browse.py::upload_paper` constructs a
`ChunkFtsIndex` from its own request connection and passes it explicitly, so no `VectorStore`
instance holds a connection across more than one request's `add_chunks` call. CLI callers that
never pass `fts=` at call time are unaffected -- a CLI invocation's connection is already scoped
to the one process, so binding `fts` at `VectorStore` construction there does not reproduce the
defect this ADR closes.

### Project-scoped lookups on the GUI's request/mutation path

Independently, but discovered while auditing every GUI route for connection scope: three GUI
lookups resolved a project-owned row by id/name alone, with no `project_id` filter --
`SocraticSessionsRepo.get`, `FormalizationSessionsRepo.get`, and `gui/access.py`'s use of the
unscoped `CollectionsRepo.get_by_name`. `CollectionsRepo.get_by_name` already carries the documented
cross-project defect ADR-042 closed for the collection-scope/retrieval data plane (`WHERE name=?
ORDER BY created_at LIMIT 1`, no project filter); `gui/access.py::assert_collection_accessible` was
the one caller ADR-042 did not reach, since S03 was scoped to retrieval, not the GUI. This ADR adds
narrow, additive `get_for_project(id, project_id)` methods to `SocraticSessionsRepo` and
`FormalizationSessionsRepo` (mirroring `CollectionsRepo.get_by_project_and_name` from ADR-042) and
updates every GUI detail/mutation route to use them, and updates `assert_collection_accessible` to
require an explicit `project_id` and call `get_by_project_and_name` instead of `get_by_name`. The
existing unscoped methods are left in place, unmodified, for any caller that does not need
project-scoping.

## Consequences

- Every future card that touches GUI request handling (S08 provider bounding, S09A job leases,
  S11 browser-boundary hardening, S12A upload staging) inherits one connection-scoping convention
  instead of reaching for `deps.database.connect()` and re-introducing the singleton.
- `formalization/engine.py` and `socratic/engine.py`'s existing multi-write transaction bodies
  (e.g. `formalization/engine.py:588` sharing one connection across a job/session/run write) are
  unchanged by this ADR -- they already receive one coherent connection through their `*Deps`
  dataclass; this ADR only changes *which* connection that is (request-scoped, not the singleton),
  not how the engines use it.
- `Database.connect()`'s cached-singleton contract remains exactly as documented for CLI use; this
  ADR does not touch `Runtime` or any CLI command.

## Alternatives rejected

- **A formal `UnitOfWork` class wrapping multiple repos.** Rejected: the existing `*Deps`
  dataclasses (`AskDeps`, `SocraticDeps`, `FormalizationDeps`) already bundle several repos under
  one connection; the missing piece was making *that* connection request-scoped, not building a
  new abstraction around it. Introducing a formal `UnitOfWork` type would touch `core/`,
  `socratic/`, and `formalization/` beyond what this card's GUI-adapter scope allows (rule 3: no
  drive-by architecture rewrites).
- **Connection pooling.** Rejected as unnecessary for a single-user, loopback-only GUI (ADR-036);
  a fresh `sqlite3.connect()` per request against a local file is cheap, and pooling would add
  lifecycle complexity without a corresponding correctness or performance requirement here.
- **Leave `check_same_thread=False`.** Rejected: it was the mechanism that let the singleton
  defect exist in the first place; keeping it after every connection is request-private would only
  mask, not prevent, a future regression back to shared-connection use.
