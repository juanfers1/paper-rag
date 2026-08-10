# Hardening card S07 — Give each request an isolated SQLite connection

**Card:** S07 from `docs/plans/forensic-remediation-roadmap.md` (Block B, lines 547-581).
**Directive:** PR #18 (S03) is Sol-approved and owner-merged into `main` at `5a7cc4a`; required CI
on that head is `completed/success` (1/1 checks). This branch is cut from that exact commit.
**Branch:** `fix/s07-isolated-request-connections`, off latest green `main` (`5a7cc4a`).
**Scope authority:** this per-card plan refines interfaces only; the umbrella roadmap card (S07
entry, roadmap lines 547-581) is the outcome/scope authority and may not be expanded here.

## Entry gate

- S03 (PR #18) Sol-approved and owner-merged; live-head CI `1/1` verified on GitHub before
  branching (merge commit `5a7cc4a`, "Verified", checks `1/1`).
- Branched from that exact `origin/main` tip, not a cached/stale local ref (`git fetch origin
  main` confirmed `origin/main == 5a7cc4a` before `git checkout -B`).
- S07 depends only on S01 (merged, per the roadmap's dependency table, line 118) — no other
  in-flight dependency.

## Objective

Remove the single, process-lifetime, cross-thread-shared SQLite connection the GUI currently
serves every request through, and replace it with a connection factory that gives each HTTP
request (or, for a single logically-atomic multi-repository write, one explicit unit of work) its
own SQLite connection — opened with `foreign_keys=ON`, `journal_mode=WAL`, and a `busy_timeout`,
and closed deterministically when the request/unit of work ends, on every exit path.

## Why now — the defect this card closes

`gui/app.py::_build_deps` constructs exactly one `Database(db_path, check_same_thread=False)`,
calls `database.connect()` once at process startup, and stores the resulting single
`sqlite3.Connection` inside the long-lived `GuiDeps` dataclass. Every GUI route handler —
`browse.py`, `ask.py`, `socratic.py`, `formalize.py` — reaches this same connection object via
`deps.database.connect()` (which returns the cached singleton, `db/database.py:41-54`) or via
`GuiDeps._connection()`/`GuiDeps.*_deps()` (`gui/deps.py`, all of which call
`self.database.connect()`). FastAPI serves concurrent requests across worker threads
(`run_in_threadpool`); `check_same_thread=False` was set specifically to let those threads share
this one connection object, which is exactly the shared-connection transaction-corruption pattern
named in the roadmap's finding table (`docs/plans/forensic-remediation-roadmap.md:149`, "Shared
SQLite transaction corruption") and independently confirmed at `docs/work/engineer-trace.md:441`.
Two concrete consequences, both reproduced red-first before any fix:

1. **`busy_timeout` is never set explicitly** (`grep -r busy_timeout` returns zero matches before
   this card). In practice this is currently masked by `sqlite3.connect()`'s own `timeout=5.0`
   default (which internally applies the equivalent of `PRAGMA busy_timeout=5000`) -- so, corrected
   from an earlier draft of this plan, lock contention is not in fact unbounded today. It is still
   an *implicit, undocumented-in-this-codebase* guarantee: nothing stops a future call site from
   passing `timeout=0` (or a driver/Python version change) and silently reintroducing immediate
   `sqlite3.OperationalError: database is locked` failures. S07 makes `busy_timeout` an explicit
   `PRAGMA` on every connection so the guarantee is intentional and tested, not accidental.
2. **One request's rollback can affect another request's in-flight write.** Because every
   concurrent request shares the same `sqlite3.Connection` object (and therefore the same
   uncommitted transaction state across whichever thread happens to touch it), a `with conn:`
   block failing and rolling back in one request's code path can roll back writes a *different*
   concurrent request already issued on the same connection but had not yet reached its own
   `with conn:` commit boundary.

Separately, `VectorStore` (`core/vectorstore.py`) holds an optional `_FtsSink` (`ChunkFtsIndex`,
`retrieval/signals.py`) bound to a `sqlite3.Connection` at construction time; `_build_deps` binds
it to the same process-lifetime singleton (`gui/app.py`, `store = VectorStore(..., fts=
ChunkFtsIndex(connection))`), so every future `store.add_chunks()` call across the process's
lifetime writes lexical-index rows through that one long-lived connection too — the same defect,
one layer down.

Finally, GUI detail/mutation routes that look a project-owned row up by id alone —
`SocraticSessionsRepo.get(session_id)`, `FormalizationSessionsRepo.get(session_id)`, and
`gui/access.py::assert_collection_accessible`'s use of the unscoped
`CollectionsRepo.get_by_name(name)` — never filter by `project_id`. `CollectionsRepo.get_by_name`
already carries exactly this documented cross-project defect from S03/ADR-042 (`WHERE name=?
ORDER BY created_at LIMIT 1`, no project filter); `gui/access.py` is the one caller ADR-042 did
not yet close, since S03 was scoped to the collection-scope/retrieval data plane, not the GUI.

## Design

### `Database` (`db/database.py`)

- New `busy_timeout_ms: int = 5000` constructor parameter.
- New private `_configure(conn)` helper: sets `row_factory`, `PRAGMA foreign_keys=ON`, `PRAGMA
  journal_mode=WAL`, `PRAGMA busy_timeout=<busy_timeout_ms>`. `connect()` (existing cached/shared
  connection, used by CLI's `Runtime` and migrations) is refactored to call it — no behavior
  change beyond gaining `busy_timeout`.
- New `new_connection() -> sqlite3.Connection`: always opens and configures a brand-new
  connection; never cached, never returned twice. This is the request/unit-of-work factory.
- New `connection() -> contextmanager[sqlite3.Connection]`: opens via `new_connection()`, yields
  it, and closes it in a `finally` block — closes on normal return, on any exception (including
  `asyncio.CancelledError`, which is just another exception from the interpreter's perspective),
  and therefore on cancellation.

`connect()`/the cached singleton is **not removed** — `Runtime` (CLI) still uses it, correctly,
because one CLI invocation is one process is one unit of work already; migrations and the
CLI's own PRAGMA parity are the only remaining consumers. `database.migrate()` is unchanged.

### `GuiDeps` (`gui/deps.py`)

- `ProviderFactory` gains a third parameter: `Callable[[str, AppConfig, sqlite3.Connection],
  ProviderRegistry]`. The two consuming dataclasses, `AskDeps.provider_factory` /
  `SocraticDeps.provider_factory` / `FormalizationDeps.provider_factory` (in `core/`, `socratic/`,
  `formalization/`), are **not** touched — they stay the existing zero-arg
  `Callable[[], ProviderRegistry]`; `GuiDeps.ask_deps`/`socratic_deps`/`formalization_deps` close
  over the caller-supplied request connection in a lambda, so no code outside `gui/` changes type.
- `_connection()` is removed. `ask_deps`, `socratic_deps`, `formalization_deps`, `collections_repo`
  each gain a required `conn: sqlite3.Connection` parameter, supplied by the route handler.
- New `request_connection()` — thin delegate to `self.database.connection()` — is the one seam
  GUI route handlers use to obtain their request's connection.

### `_build_deps` (`gui/app.py`)

- `Database(db_path, check_same_thread=True, ...)` — **not** `False` any more. Once every request
  owns a private connection touched only by the one thread that opened it, `check_same_thread`'s
  default protection is correct again and actively catches any future regression that tries to
  share a connection across threads (it was disabled specifically to permit the pattern this card
  removes).
- Startup bootstrap uses `with database.connection() as conn: ids = ensure_bootstrap(conn,
  config)` instead of the cached `database.connect()` — the GUI's request-serving path never calls
  `Database.connect()` again after this change.
- `store = VectorStore(chroma_path, selected_embedder, fts=None, ...)` — no connection bound at
  construction; see `VectorStore.add_chunks` below for the replacement.
- The `provider_factory` closure gains a `conn: sqlite3.Connection` parameter and uses it instead
  of `database.connect()`.

### `VectorStore.add_chunks` (`core/vectorstore.py`)

- Gains an optional per-call `fts: _FtsSink | None = None` parameter: `sink = fts if fts is not
  None else self._fts`. Existing callers that never pass `fts=` (CLI's `Runtime.store`, which
  already binds a real, per-CLI-invocation connection — not the defect this card targets) are
  unaffected. `browse.py::upload_paper` is updated to construct `ChunkFtsIndex(conn)` from its own
  request connection and pass it explicitly, so no `VectorStore` ever holds a connection across
  requests again.

### `gui/access.py`

- `assert_collection_accessible` gains a required `project_id: str` keyword parameter and calls
  `repo.get_by_project_and_name(project_id, name)` (the narrow, project-scoped method S03/ADR-042
  already added to `CollectionsRepo`) instead of the unscoped `get_by_name(name)`. The existing
  `name is None or name == "default"` early return (ADR-037's picker convenience) is unchanged —
  that is surface control, not the data-plane gap this card closes.

### `db/repos.py`

- New narrow methods, additive, mirroring the S03/ADR-042 pattern (existing unscoped methods are
  left in place, unmodified, for callers that do not need project-scoping):
  `SocraticSessionsRepo.get_for_project(session_id, project_id)` and
  `FormalizationSessionsRepo.get_for_project(session_id, project_id)`, both
  `WHERE id=? AND project_id=?`.

### GUI route handlers (`gui/views/{browse,ask,socratic,formalize}.py`)

Every route handler that touches SQLite opens exactly one connection via `with
deps.request_connection() as conn:` and threads that same `conn` through every helper/`*_deps`
call made for the rest of that handler's execution — including a read used only to decide which
collection/session a subsequent write applies to, and any trailing re-read used to render the
response after a mutation. This is what "one explicit unit-of-work connection" means operationally
here: a whole logical GUI request (validate -> look up -> mutate -> re-read-for-render) shares one
connection end to end, never a different one for the read than the write. Helpers gain an explicit
`conn` parameter: `_validate_collection`, `_session_row` (socratic.py, formalize.py),
`_render_session_view` (formalize.py). Purely config-driven helpers that never touch SQLite
(`_picker_collections`, form parsing) are unchanged. Session/document lookups that resolve a
project-owned row for a GUI detail/mutation route use the new `get_for_project` methods instead of
the unscoped `get`; `browse.py`'s `default`-collection lookup uses
`deps.collections_repo(conn).get_by_project_and_name(deps.project_id, "default")`.

## Out of scope

S04 (retrieval-path collection filtering), S08 (provider retry/deadline bounding), S09A/S09B
(job leases, provider deduplication, stale-job restart semantics), Postgres or multi-user support,
any GUI visual/UX change, any new migration or schema column (no schema changes at all — this card
is connection-lifecycle only), and any change to `formalization/engine.py`'s or
`socratic/engine.py`'s internal multi-write transaction bodies (they already receive one coherent
connection through their `*Deps` dataclass; this card only changes *which* connection that is —
request-scoped instead of the singleton — not how the engines use it).

## Required tests (adversarial, red-first)

1. Two threads, released by a `threading.Barrier`, both create a uniquely-constrained row (e.g. a
   `technique_cards` row sharing a `(proof_unit_id, taxonomy_version)` unique pair) through
   independent request-scoped connections; the DB constraint -- not connection corruption --
   resolves the race (one succeeds, one gets `IntegrityError`, no `OperationalError`/hang).
2. Parallel fake Ask/Socratic/Formalization "requests" (built directly against `GuiDeps`, driven
   through `TestClient` with a `threading.Barrier` forcing synchronized starts) preserve every
   foreign key and every row of evidence -- no missing job/session/turn rows after the stress run.
3. One request's exception-triggered rollback cannot erase or commit a *different*, concurrently
   in-flight request's write (two connections, two barriers: one path raises after a partial
   write, the other commits; assert the committed row survives and the rolled-back row never
   appears).
4. `Database.connection()` closes the connection deterministically on normal return, on a raised
   exception, and on a simulated cancellation (`asyncio.CancelledError` raised inside the `with`
   block) -- verified by asserting the connection raises `sqlite3.ProgrammingError` on any
   subsequent use after each of the three exit paths.
5. Project A cannot read or mutate Project B's socratic session, formalization session, or
   collection by guessing its id -- `get_for_project`/`get_by_project_and_name` return `None` across
   the project boundary even though the row exists.
6. Post-stress `PRAGMA integrity_check` returns `ok` and `PRAGMA foreign_key_check` returns no
   rows against the same database file used by the concurrent-request stress test.
7. `Database.new_connection()`/`connection()` configure `foreign_keys=ON`, `journal_mode=WAL`, and
   the configured `busy_timeout` on every connection they hand out -- not only the cached
   `connect()` one.
8. `VectorStore.add_chunks(chunks, fts=...)` writes through the per-call sink, not any
   constructor-bound one, and a `VectorStore` built with `fts=None` never raises when `add_chunks`
   is called without an override (no sink, no-op FTS write, exactly like today's `fts=None`
   behavior for callers that never wire lexical indexing).

## Merge gate

64/64 deterministic concurrent fake requests (barrier-synchronized, not sleep-timed) succeed with
zero unexpected exceptions, zero lost committed rows, zero leaked connections, `PRAGMA
integrity_check` clean, `PRAGMA foreign_key_check` clean, and zero cross-project reads/mutations.

## Compatibility / migration / rollback

- **Schema:** none. No migration; no new column, table, or index. Pure connection-lifecycle and
  GUI-wiring change.
- **Backward compat:** `GuiDeps.ask_deps`/`socratic_deps`/`formalization_deps`/`collections_repo`
  gain a required `conn` parameter -- a breaking signature change, but every in-repo caller is
  GUI route code updated in this same PR (`gui/views/*.py`) plus test fixtures in
  `tests/test_gui_app.py` and `tests/test_s01_containment.py`; `GuiDeps` has no consumer outside
  this repository. `Database.connect()`'s existing cached-singleton contract for CLI/`migrate()`
  is unchanged. `VectorStore.add_chunks`'s new `fts` parameter is optional and additive; every
  existing call site (CLI, tests that never pass `fts=`) keeps its current behavior unchanged.
- **Rollback:** revert the commit(s); no data migration to undo, since no schema or persisted-data
  shape changed -- only which connection object serves which request, and where PRAGMAs are set.
- **ADR:** new `docs/adr/ADR-043-isolated-per-request-sqlite-connections.md`, superseding (not
  editing) ADR-003's one-line connection-config claim, since ADR-003 is now materially incomplete
  about connection lifecycle and PRAGMAs. ADR-003 itself is left unedited (append-only, rule 4).

## Validation environment (anticipated, same limitation as S03)

This sandbox has no Python 3.12 (no root for `apt`; `uv python install 3.12` fails -- the
network proxy blocks the GitHub release-asset host a standalone build would come from), and
`cli.py`/`socratic/contracts.py`'s PEP 695 syntax blocks a further set of modules from being
collected under the local Python 3.10 sanity venv used for this card's local red/green evidence.
Anything that imports `paper_rag.gui` (which imports `paper_rag.socratic`, which uses `type X = ...`
PEP 695 syntax) cannot be collected locally, on `main` today, before this card touches anything --
confirmed by running the existing, already-passing `tests/test_access.py` through the same sanity
venv and getting the identical `SyntaxError` at collection time. This means the GUI-level red
tests (`tests/test_gui_deps_connection_scope.py`, `tests/test_gui_concurrency_stress.py`,
`tests/test_access_project_scope.py`, and the 64/64 merge-gate test) can only be run red-then-green
against the required GitHub Actions CI (Python 3.12), per roadmap rule 8. The `Database`-level and
repo-level tests that do not import `paper_rag.gui`
(`tests/test_db_connection_factory.py`, `tests/test_db_project_scoped_lookups.py`,
`tests/test_vectorstore_fts_override.py`) are Python-3.10-compatible and were run locally, red
before each fix and green after, as direct evidence alongside the CI gate.

## Sol re-review round 1 -- three blockers fixed, corrective commits on the same branch

Sol's first review of PR #19 (live head `96a6641`) requested changes on three points. All three
are fixed on this branch with adversarial regressions; none change the S07 scope or the
non-goals above.

1. **[P1] The 64/64 merge gate did not exercise the roadmap-required scenarios.**
   `tests/test_gui_concurrency_stress.py` launched 64 threads directly against two session
   repositories, 16 of which raised via `ConfigError` before any write, so only 48 requests
   actually wrote; none created a job, turn, provider-call, or went through a GUI route at all.
   Fixed by rewriting the file to implement the three "Required tests" items literally:
   `test_unique_key_race_has_exactly_one_constraint_winner_no_lock_errors` (two barrier-forced
   writers race the `jobs` table's `(task_name, idempotency_key)` unique pair via raw SQL with a
   barrier between each thread's SELECT and INSERT phases -- `JobsRepo.get_or_create` was not
   usable here since its internal SELECT+INSERT has no barrier injection point -- one thread
   commits, the other gets a clean `IntegrityError`, never `OperationalError`);
   `test_64_parallel_fake_requests_through_testclient_preserve_all_evidence` (the real merge
   gate: 64 barrier-synchronized `TestClient` requests split across real `/ask`, `/socratic/start`,
   and `/formalize/start` routes with a fake, no-network provider -- all 64 reach their intended
   success outcome, and every session/turn/job/provider-call row is asserted present afterward,
   plus `PRAGMA integrity_check`/`foreign_key_check` and a connection-leak probe); and
   `test_concurrent_rollback_and_commit_are_isolated_across_two_live_connections`, which replaces
   the old sequential design (`tests/test_db_connection_factory.py`'s existing rollback test opened
   and fully closed connection A before connection B was even opened) with two barriers: one
   proves both connections are live before either has written anything, the second releases both
   threads to attempt their finalizing write at the same synchronized instant. SQLite allows only
   one writer at a time even in WAL mode, so the two writes still serialize at the engine level --
   that is the DB's job, not evidence the test is sequential; what the test proves is that
   connection A's exception-triggered rollback cannot erase or commit connection B's
   independently-finalized write. All three were confirmed to hang or fail against a naive
   first-draft implementation (the initial rollback-test draft deadlocked when a still-open write
   transaction was held across a barrier the other thread needed to reach by writing) before
   landing on the two-barrier, no-write-before-first-barrier design above.
2. **[P1] `/telemetry` leaked sessions across projects.** `gui/views/browse.py`'s `telemetry()`
   route built both reports without `project_id`, so `socratic/telemetry.py` and
   `formalization/telemetry.py` called unscoped `sessions.list_all()` and every project's
   session ids, hint/statement text, and cost appeared in every project's report. Fixed by
   threading a `project_id: str | None = None` keyword through both `render_socratic_report` and
   `render_formalization_report` into `sessions.list_all(project_id=...)` -- a scoped SQL `WHERE`,
   not a post-hoc filter over an unscoped read, per Sol's explicit instruction. `project_id`
   defaults to `None` so the CLI's existing whole-database report (`cli.py`'s `socratic_report`/
   `formalize_report` commands, which have no per-project context) is unchanged; the GUI route now
   passes `deps.project_id` explicitly. New route-level regression:
   `tests/test_gui_telemetry_project_scope.py::test_telemetry_route_never_leaks_another_projects_sessions_text_or_cost`,
   which seeds a canary Socratic and formalization session under a second project, renders
   project A's real `/telemetry` response through `TestClient`, and asserts the project-B
   session id, statement text, and distinctive cost value occur zero times in it (while
   asserting project A's own data is present, so the check cannot pass merely because the report
   came back empty). Confirmed red against the pre-fix route (the canary strings were present)
   before the fix, green after.
3. **[P2] A connection-configuration failure leaked the opened connection.**
   `Database.new_connection()` opened the file via `sqlite3.connect()` and then called
   `self._configure(conn)` (the foreign_keys/WAL/busy_timeout PRAGMAs) on the same line; if any
   PRAGMA raised, `new_connection()` itself raised before returning, so `connection()`'s own
   `try/finally` never started and the already-opened connection had no owner left to close it.
   Fixed by wrapping the `_configure` call in `try/except BaseException: conn.close(); raise`, so
   the connection is always closed before the original exception propagates. Also added
   `busy_timeout_ms > 0` validation to `Database.__init__` while this boundary was being
   hardened, per Sol's explicit suggestion. New regressions in `tests/test_db_connection_factory.py`:
   `test_new_connection_closes_the_opened_connection_if_configuration_raises` (monkeypatches
   `sqlite3.connect` to record the opened connection and `Database._configure` to raise after one
   successful PRAGMA, then asserts the recorded connection raises `sqlite3.ProgrammingError` on
   any further use) and `test_negative_or_zero_busy_timeout_ms_is_rejected`. Both confirmed red
   against the pre-fix `database.py` (the leaked connection stayed usable; no `ValueError` was
   raised for non-positive `busy_timeout_ms`), green after.

All three fixes were verified genuinely red-first: each fix was reverted in isolation
(`git stash`/manual revert of only the `src/` file, test changes kept) and the corresponding new
test was confirmed to fail for the stated reason, then the fix was restored and the same test
confirmed green.

Local re-run on the corrective head (Python 3.10 sanity venv via the same temporary,
never-committed `socratic/contracts.py` PEP-695-to-plain-alias local-verification patch
documented in "Validation environment" above, reverted immediately after each run and verified
byte-identical via `diff` before every commit): **528 passed, 2 skipped** across the
genuinely-collectible local subset (the pre-existing `cli.py` PEP 695 collection blocker
excludes the same files it always has -- unchanged from the original PR head, confirmed by an
A/B diff against unmodified `main`), `ruff check .` clean, `ruff format --check` clean on every
touched file, `mypy` clean on all 86 non-CLI source files, the `security_regression`
marker group (128 selected, 127 passed, 1 skipped) and the `concurrency` marker group (15
selected, 14 passed, 1 skipped) both green.

The updated 64/64 merge gate claim: **all 64 of 64** barrier-synchronized fake Ask/Socratic/
Formalization requests through real `TestClient` routes reach their intended success outcome --
this supersedes the original PR's "48 of 64 wrote, 16 were expected pre-write refusals" framing,
which Sol correctly identified as not the positive concurrency proof the roadmap requires.

## Post-round-1 addendum to "Required tests"

Items 1-3 above (unique-key race, TestClient-driven parallel-request evidence preservation,
genuinely concurrent rollback/commit isolation) are now implemented as literally specified.
Items 4-8 were already satisfied at the original PR head and are unchanged by this round.

## Milestones

1. **M1 -- Failing tests.** Six new files: `tests/test_db_connection_factory.py` (connection
   factory lifecycle, rollback isolation, busy_timeout regression guard, plus a deterministic,
   thread-free reproduction of the actual shared-singleton entanglement defect against *today's*
   `Database.connect()`), `tests/test_db_project_scoped_lookups.py` (`get_for_project` cross-project
   denial), `tests/test_vectorstore_fts_override.py` (per-call `fts` override), and three GUI-level
   files gated on CI (`tests/test_gui_deps_connection_scope.py`, `tests/test_gui_concurrency_stress.py`
   including the 64/64 merge-gate test, `tests/test_access_project_scope.py`) -- all red against the
   pre-fix `Database`/`GuiDeps`/`gui/access.py` (confirmed locally where collectible; confirmed by
   design plus the identical, pre-existing `test_access.py` collection failure where not).
2. **M2 -- `Database` connection factory.** `new_connection()`/`connection()`/`_configure()`
   (PRAGMA + busy_timeout tests go green).
3. **M3 -- `GuiDeps` + `gui/app.py` request-scoped wiring.** `ProviderFactory`/`*_deps`/
   `collections_repo` gain `conn`; `_build_deps` stops using the singleton; `VectorStore.add_chunks`
   gains the per-call `fts` override.
4. **M4 -- GUI route handlers.** Every `gui/views/*.py` route threads its own request connection;
   `gui/access.py` and the two new `get_for_project` repo methods close the project-id gap.
5. **M5 -- ADR-043.** Written alongside M2/M3 (the invariant is fixed before the code that
   implements it is documented as final, not after the fact).
6. **M6 -- Concurrency/adversarial suite + full local suite + PR.** 64/64 concurrent fake requests,
   integrity/foreign-key checks, cross-project denial, connection-leak-recovery tests; full
   pytest (local-capable subset) / ruff / format / mypy green; open one S07 PR for Sol review with
   required GitHub Actions CI green on the live head. Claude does not merge.

## Sol re-review round 2 -- telemetry joins scoped at the SQL boundary

Sol's re-review of the round-1 corrective head accepted the real concurrency gate and connection
configuration cleanup, but found that telemetry still crossed the project boundary below the
session query:

- `render_formalization_report` selected every formalization job, then associated jobs to the
  already-scoped sessions using the unvalidated `formalization_session_id` JSON metadata field. A
  project-B job could name a project-A session and make B's provider cost appear in A's report.
- `render_socratic_report` selected every joined turn/job row before retaining only rows whose
  session id appeared in the scoped session set. That fetched foreign rows across the trust
  boundary and also trusted a turn whose session belonged to A but whose separately referenced
  job belonged to B (the schema has no constraint requiring those projects to match).

The correction extends the existing repository reads with an optional `project_id`, preserving
their whole-database behavior when omitted for CLI callers. The GUI telemetry path supplies its
project id end to end:

- `JobsRepo.list_for_task(..., project_id=...)` filters jobs in SQL before formalization metadata is
  parsed or any job id reaches provider-cost aggregation.
- `SocraticTurnsRepo.list_all_with_jobs(project_id=...)` joins `socratic_sessions` and requires
  both the session and the referenced job to belong to the requested project. Requiring both sides
  fails closed if a malformed cross-project turn/job relationship exists.

The route regression now creates both cross-project relationships -- formalization metadata that
names a local session and a local Socratic turn that references a foreign job -- with distinctive
foreign costs and asserts neither can enter project A's report. It also traces the real request
connection and requires project predicates on both telemetry queries, so a future unscoped read
followed by a Python-side filter cannot pass merely because foreign canaries are absent from
rendered HTML.
The CLI-default telemetry tests remain unchanged and green, proving omission of `project_id` still
produces the intentional whole-database report.
