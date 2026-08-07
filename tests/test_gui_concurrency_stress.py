"""S07 merge gate — 64/64 synchronized concurrent fake requests without corruption.

Red-first: this exercises the full request-scoped-connection surface
(``GuiDeps.request_connection()`` + per-call repos) under real thread concurrency,
synchronized with ``threading.Barrier`` (never sleeps) so every "fake request" begins
its unit of work at the same instant. Pre-S07 this fails immediately because
``request_connection()`` does not exist; post-S07 all 64 must complete cleanly, the
database must pass ``PRAGMA integrity_check`` / ``PRAGMA foreign_key_check``, and no
connection may leak (proven by a fresh connection acquiring the write lock without
blocking immediately afterward).
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from paper_rag.config import AppConfig
from paper_rag.db import Database, FormalizationSessionsRepo, SocraticSessionsRepo, ensure_bootstrap
from paper_rag.errors import ConfigError
from paper_rag.gui import GuiDeps

CFG = """
providers:
  fake: {type: openai-compatible, base_url: http://localhost:1/v1, requires_api_key: false}
models:
  fake/model: {provider: fake, retention_class: local-only}
tasks:
  ask: {models: [fake/model]}
"""


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    p = tmp_path / "config.yaml"
    p.write_text(CFG)
    return AppConfig.load(p, env={})


@pytest.fixture
def database(tmp_path: Path, config: AppConfig) -> Database:
    d = Database(tmp_path / "t.sqlite3")
    d.migrate()
    with d.connection() as conn:
        ensure_bootstrap(conn, config)
    return d


def _minimal_deps(database: Database, config: AppConfig, project_id: str) -> GuiDeps:
    def provider_factory(
        prompt_version: str, selected_config: AppConfig, conn: sqlite3.Connection
    ) -> None:
        raise AssertionError("not exercised in this stress test")

    from paper_rag.core import DeterministicHashEmbedder, VectorStore
    from paper_rag.policy import PolicyEngine

    return GuiDeps(
        config=config,
        engine=PolicyEngine(config),
        provider_factory=provider_factory,  # type: ignore[arg-type]
        database=database,
        store=VectorStore(database.path.parent / "chroma", DeterministicHashEmbedder(), fts=None),
        statements_index=None,  # type: ignore[arg-type]
        cards_index=None,  # type: ignore[arg-type]
        project_id=project_id,
    )


@pytest.mark.concurrency
def test_64_synchronized_concurrent_fake_requests_complete_without_corruption(
    tmp_path: Path, database: Database, config: AppConfig
) -> None:
    """64 barrier-synchronized fake requests, all acquiring their own connection at
    the same instant. 16 simulate an early-validation failure (e.g. an unknown
    collection, raised before any repo write is reached -- the actual shape of every
    real GUI handler in this repo: ``_validate_collection`` runs before
    ``socratic_deps``/``formalization_deps`` are built) and write nothing; the other
    48 perform a real two-repo write (socratic + formalization session) and succeed.
    (Repo ``create`` methods commit their own internal ``with self._conn:`` block --
    S07 does not change that -- so a *later* raise in the same request cannot roll an
    already-committed repo write back; that is not the property under test here. What
    S07 guarantees is connection isolation: one request's failure, or one request's
    committed write, never touches a different concurrent request's connection.)
    """
    with database.connection() as conn:
        (project_id,) = conn.execute("SELECT id FROM projects LIMIT 1").fetchone()
    deps = _minimal_deps(database, config, str(project_id))

    n = 64
    n_failing = 16  # a chunk of the 64 fail before performing any write
    barrier = threading.Barrier(n)
    errors: list[BaseException] = []
    completed: list[int] = []
    lock = threading.Lock()

    def fake_request(i: int) -> None:
        should_fail = i < n_failing
        try:
            barrier.wait()  # all 64 begin their unit of work at the same instant
            with deps.request_connection() as conn:
                if should_fail:
                    raise ConfigError(f"fake request {i}: simulated early validation failure")
                socratic = SocraticSessionsRepo(conn)
                formalization = FormalizationSessionsRepo(conn)
                session_id = socratic.create(
                    project_id=deps.project_id,
                    statement=f"statement-{i}",
                    user_progress="",
                    session_id=f"socratic-{i}",
                )
                formalization.create(
                    project_id=deps.project_id,
                    statement_text=f"formalize-{i}",
                    session_id=f"formalization-{i}",
                )
                # read-your-own-write within the same unit of work
                assert socratic.get(session_id) is not None
            with lock:
                completed.append(i)
        except ConfigError:
            if not should_fail:
                raise
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=fake_request, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == [], f"unexpected errors: {errors!r}"
    assert sorted(completed) == sorted(i for i in range(n) if i >= n_failing), (
        "every non-failing fake request must complete; every failing one must not"
    )

    with database.connection() as verify:
        socratic_count = verify.execute("SELECT COUNT(*) FROM socratic_sessions").fetchone()[0]
        formalization_count = verify.execute(
            "SELECT COUNT(*) FROM formalization_sessions"
        ).fetchone()[0]
        integrity = verify.execute("PRAGMA integrity_check").fetchone()[0]
        fk_violations = verify.execute("PRAGMA foreign_key_check").fetchall()

    assert socratic_count == n - n_failing
    assert formalization_count == n - n_failing
    assert integrity == "ok"
    assert fk_violations == []

    # No connection leak: a brand-new connection must acquire the write lock
    # immediately (no busy/lock error) right after the stress run.
    leak_probe = sqlite3.connect(database.path, timeout=0)
    try:
        leak_probe.execute("BEGIN IMMEDIATE")
        leak_probe.execute(
            "INSERT INTO socratic_sessions (id, project_id, statement, user_progress) "
            "VALUES ('leak-probe', ?, 's', '')",
            (deps.project_id,),
        )
        leak_probe.commit()
    finally:
        leak_probe.close()


@pytest.mark.security_regression
def test_cross_project_session_lookup_fails_closed_under_the_new_scoped_api(
    database: Database, config: AppConfig
) -> None:
    with database.connection() as conn:
        (project_id,) = conn.execute("SELECT id FROM projects LIMIT 1").fetchone()
        (user_id,) = conn.execute("SELECT id FROM users LIMIT 1").fetchone()
        other_project_id = "other-project-id"
        with conn:
            conn.execute(
                "INSERT INTO projects (id, user_id, name) VALUES (?, ?, ?)",
                (other_project_id, user_id, "other-project"),
            )
        sessions = SocraticSessionsRepo(conn)
        session_id = sessions.create(project_id=str(project_id), statement="s", user_progress="")
        assert sessions.get_for_project(session_id, str(project_id)) is not None
        assert sessions.get_for_project(session_id, other_project_id) is None
