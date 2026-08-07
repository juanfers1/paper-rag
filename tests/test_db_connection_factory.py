"""S07 — per-connection lifecycle guarantees (ADR-043).

Red-first: as of the pre-S07 ``Database``, only ``connect()`` exists (one cached,
process-lifetime connection). These tests exercise the new ``Database.connection()``
unit-of-work factory and the configuration it must apply to *every* connection it
hands out. They are written to be the final assertions (not throwaway probes): most
fail against pre-fix code with ``AttributeError`` (the method does not exist yet) and
must pass unchanged once S07 lands.

Note on ``busy_timeout``: Python's ``sqlite3.connect()`` already applies an *implicit*
5s busy timeout via its ``timeout=`` parameter default, so raw "is busy_timeout set"
is not, by itself, evidence of a defect — an earlier draft of this plan overclaimed
that gap. The real, empirically-reproduced defect (see
``test_shared_singleton_connection_lets_an_unrelated_insert_be_rolled_back_by_someone_elses_failure``
below) is that ``GuiDeps`` hands out the *same connection object* to every request, so
Python's per-connection implicit-transaction bookkeeping entangles unrelated requests'
writes. S07 still makes ``busy_timeout`` an explicit, intentional ``PRAGMA`` on every
connection (defends against a future ``timeout=0`` or a driver default change silently
reintroducing lock errors) rather than leaving correctness dependent on an undocumented
driver default.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from paper_rag.config import AppConfig
from paper_rag.db import Database, JobsRepo, ensure_bootstrap

pytestmark = pytest.mark.concurrency

CFG = """
providers:
  local: {type: openai-compatible, base_url: http://localhost:8000/v1, requires_api_key: false}
models:
  local/llama: {provider: local, retention_class: local-only}
tasks:
  ask: {models: [local/llama]}
"""


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    p = tmp_path / "config.yaml"
    p.write_text(CFG)
    return AppConfig.load(p, env={})


def test_shared_singleton_connection_lets_unrelated_insert_be_rolled_back_by_failure(
    tmp_path: Path,
) -> None:
    """The actual, empirically-verified defect: today's ``GuiDeps._connection()``
    returns ``database.connect()``'s single cached connection to every request. Two
    unrelated logical requests sharing that one object share its implicit-transaction
    bookkeeping too, so request B's insert -- which never itself raised -- vanishes
    when request A's own later error rolls back. No threads/timing needed: reusing the
    identical connection object *is* the defect, and it reproduces every run.
    """
    database = Database(tmp_path / "t.sqlite3")
    database.migrate()
    conn = database.connect()  # today's actual singleton, exactly as GuiDeps wires it
    conn.execute("CREATE TABLE probe (id TEXT PRIMARY KEY)")
    conn.commit()

    with pytest.raises(RuntimeError):
        with conn:
            conn.execute("INSERT INTO probe VALUES ('request-a-own-write')")
            # "request B" reuses the identical shared connection mid-transaction --
            # today's real GuiDeps behavior, since every deps.*_deps() call resolves
            # to this same cached object.
            conn.execute("INSERT INTO probe VALUES ('request-b-unrelated-write')")
            raise RuntimeError("request A's own logic fails, after request B already wrote")

    rows = {row[0] for row in conn.execute("SELECT id FROM probe")}
    assert rows == set(), (
        "today's defect: request B's unrelated write was entangled in request A's "
        f"transaction and rolled back with it too (found rows: {rows!r})"
    )


def test_connection_factory_returns_independent_connections(tmp_path: Path) -> None:
    """Two calls to ``connection()`` must never hand back the same object -- the whole
    point of S07 is that requests stop sharing one connection."""
    database = Database(tmp_path / "t.sqlite3")
    database.migrate()
    with database.connection() as first, database.connection() as second:
        assert first is not second
        assert isinstance(first, sqlite3.Connection)
        assert isinstance(second, sqlite3.Connection)


def test_connection_factory_configures_foreign_keys_wal_and_busy_timeout(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "t.sqlite3")
    database.migrate()
    with database.connection() as conn:
        (fk,) = conn.execute("PRAGMA foreign_keys").fetchone()
        (journal_mode,) = conn.execute("PRAGMA journal_mode").fetchone()
        (busy_timeout,) = conn.execute("PRAGMA busy_timeout").fetchone()
        assert fk == 1
        assert str(journal_mode).lower() == "wal"
        assert busy_timeout > 0


def test_new_connection_closes_the_opened_connection_if_configuration_raises(
    tmp_path: Path,
) -> None:
    """S07 fix (Sol PR #19 review point 3): ``new_connection`` opens the file *then*
    calls ``_configure`` (foreign_keys/WAL/busy_timeout PRAGMAs). If any PRAGMA
    raises, ``new_connection`` itself raises before returning, so
    ``Database.connection()``'s own ``try/finally`` never even starts -- the
    already-opened ``sqlite3.Connection`` was leaked. Force a configuration failure
    and prove the opened connection was closed (not merely abandoned) rather than
    left open with no owner."""
    database = Database(tmp_path / "t.sqlite3")
    database.migrate()

    opened: list[sqlite3.Connection] = []
    real_connect = sqlite3.connect

    def spying_connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        conn = real_connect(*args, **kwargs)  # type: ignore[arg-type]
        opened.append(conn)
        return conn

    def failing_configure(conn: sqlite3.Connection) -> sqlite3.Connection:
        conn.execute("PRAGMA foreign_keys=ON")
        raise sqlite3.OperationalError("simulated PRAGMA failure during configuration")

    monkeypatch_targets = (
        (sqlite3, "connect", spying_connect),
        (database, "_configure", failing_configure),
    )
    originals = [(obj, name, getattr(obj, name)) for obj, name, _ in monkeypatch_targets]
    for obj, name, replacement in monkeypatch_targets:
        setattr(obj, name, replacement)
    try:
        with pytest.raises(sqlite3.OperationalError):
            database.new_connection()
    finally:
        for obj, name, original in originals:
            setattr(obj, name, original)

    assert len(opened) == 1, "expected exactly one sqlite3.connect() call"
    leaked_conn = opened[0]
    with pytest.raises(sqlite3.ProgrammingError):
        leaked_conn.execute("SELECT 1")


def test_negative_or_zero_busy_timeout_ms_is_rejected(tmp_path: Path) -> None:
    """S07 fix (Sol PR #19 review point 3): validate ``busy_timeout_ms`` while this
    boundary is being hardened, so a caller can never silently configure every
    connection with a non-positive (no-op or invalid) busy timeout."""
    for bad_value in (0, -1, -5000):
        with pytest.raises(ValueError, match="busy_timeout_ms"):
            Database(tmp_path / "t.sqlite3", busy_timeout_ms=bad_value)


def test_connection_closes_deterministically_after_success(tmp_path: Path) -> None:
    database = Database(tmp_path / "t.sqlite3")
    database.migrate()
    with database.connection() as conn:
        conn.execute("SELECT 1")
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def test_connection_closes_deterministically_after_an_exception(tmp_path: Path) -> None:
    database = Database(tmp_path / "t.sqlite3")
    database.migrate()
    leaked: sqlite3.Connection | None = None
    with pytest.raises(RuntimeError):
        with database.connection() as conn:
            leaked = conn
            conn.execute("SELECT 1")
            raise RuntimeError("simulated request failure")
    assert leaked is not None
    with pytest.raises(sqlite3.ProgrammingError):
        leaked.execute("SELECT 1")


def test_connection_closes_deterministically_on_cancellation(tmp_path: Path) -> None:
    """asyncio.CancelledError is, to the interpreter, just another exception type --
    the ``connection()`` context manager's ``finally`` must close on it exactly like
    any other error path (no real event loop needed for this to be a valid proof)."""
    import asyncio

    database = Database(tmp_path / "t.sqlite3")
    database.migrate()
    leaked: sqlite3.Connection | None = None
    with pytest.raises(asyncio.CancelledError):
        with database.connection() as conn:
            leaked = conn
            raise asyncio.CancelledError()
    assert leaked is not None
    with pytest.raises(sqlite3.ProgrammingError):
        leaked.execute("SELECT 1")


def test_a_write_transaction_that_raises_rolls_back_without_touching_other_connections(
    tmp_path: Path, config: AppConfig
) -> None:
    """Rollback isolation: two independent unit-of-work connections to the same file.
    One holds a still-open transaction (multiple statements, not yet committed) and
    then raises (rollback of everything in *that* transaction); the other's
    independently committed write on a different connection must survive untouched --
    the fix's whole point, and the direct opposite of the entanglement proven above
    against today's shared singleton. (Using raw SQL rather than a repo method here
    deliberately: repo methods like ``JobsRepo.get_or_create`` commit their own
    ``with self._conn:`` block internally, so they are not a multi-statement
    in-progress transaction by the time a caller further up might raise.)"""
    database = Database(tmp_path / "t.sqlite3")
    database.migrate()
    with database.connection() as boot_conn:
        ids = ensure_bootstrap(boot_conn, config)
    project_id = str(ids["project_id"])

    def _insert_job(conn: sqlite3.Connection, key: str) -> None:
        conn.execute(
            "INSERT INTO jobs (id, project_id, task_name, idempotency_key, "
            "prompt_version, config_hash, input_content_hash) "
            "VALUES (?, ?, 't', ?, 'v1', ?, ?)",
            (key, project_id, key, "h" * 64, "i" * 64),
        )

    with pytest.raises(RuntimeError):
        with database.connection() as conn_a:
            _insert_job(conn_a, "job-a-1")
            _insert_job(conn_a, "job-a-2")
            raise RuntimeError("request A's own logic fails mid-transaction")

    with database.connection() as conn_b:
        with conn_b:
            _insert_job(conn_b, "job-b")

    with database.connection() as verify:
        rows = {
            row["idempotency_key"] for row in verify.execute("SELECT idempotency_key FROM jobs")
        }
    assert rows == {"job-b"}, (
        "job-a-1/job-a-2 (still-open, never-committed transaction on connection A) "
        "should have rolled back entirely on connection close after the raise; "
        f"job-b, committed on independent connection B, must survive untouched (found {rows!r})"
    )


def test_busy_timeout_serializes_concurrent_writers_instead_of_erroring(
    tmp_path: Path, config: AppConfig
) -> None:
    """Regression guard: barrier-forced simultaneous writers on *separate*
    connections to the same file must all succeed. Explicitly asserting
    ``busy_timeout`` is configured on every connection (rather than relying on the
    driver's undocumented-in-this-codebase default) protects this from silently
    breaking if a future connection is opened with ``timeout=0``. Deterministic via
    ``threading.Barrier`` -- no sleeps."""
    db_path = tmp_path / "t.sqlite3"
    database = Database(db_path)
    database.migrate()
    with database.connection() as boot_conn:
        ids = ensure_bootstrap(boot_conn, config)
    project_id = str(ids["project_id"])

    n = 8
    barrier = threading.Barrier(n)
    errors: list[BaseException] = []

    def writer(i: int) -> None:
        try:
            barrier.wait()
            with database.connection() as conn:
                JobsRepo(conn).get_or_create(
                    project_id=project_id,
                    task_name="t",
                    idempotency_key=f"job-{i}",
                    requested_model_id=None,
                    prompt_version="v1",
                    config_hash="h" * 64,
                    input_content_hash="i" * 64,
                )
        except BaseException as exc:  # noqa: BLE001 - captured for the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == [], f"unexpected errors under concurrent writers: {errors!r}"
    with database.connection() as verify:
        (count,) = verify.execute("SELECT COUNT(*) FROM jobs").fetchone()
    assert count == n
