"""S07 merge gate — the roadmap's required adversarial concurrency scenarios.

Sol review (PR #19) found the original version of this file insufficient: it drove
64 threads directly against two session repositories rather than through real
Ask/Socratic/Formalization requests, never tested a genuine unique-key race, and its
"rollback/commit isolation" test was sequential (connection A closed before connection
B even opened) rather than genuinely concurrent. This file replaces that with the
three adversarial scenarios required by
``docs/plans/hardening-s07-isolated-request-connections.md``'s "Required tests"
section, plus the cross-project denial test:

1. ``test_unique_key_race_has_exactly_one_constraint_winner_no_lock_errors`` -- two
   threads, barrier-forced to both observe "no existing row" before either writes,
   race to insert the same uniquely-constrained key on independent connections. The
   DB constraint resolves the race (one write, one clean ``IntegrityError``) -- never
   an ``OperationalError`` or a hang.
2. ``test_64_parallel_fake_requests_through_testclient_preserve_all_evidence`` -- the
   64/64 merge gate itself, rebuilt: 64 barrier-synchronized real HTTP requests
   through ``TestClient`` against ``/ask``, ``/socratic/start``, and
   ``/formalize/start`` (a fake, no-network provider), all 64 reaching their intended
   success outcome (this is a *positive* concurrency proof, not a mix of successes and
   expected refusals), with every job/session/turn/provider-call row surviving intact.
3. ``test_concurrent_rollback_and_commit_are_isolated_across_two_live_connections`` --
   two connections open at the same time (barrier 1), one raises and rolls back while
   the other commits at the same instant (barrier 2) -- never sequential.
4. ``test_cross_project_session_lookup_fails_closed_under_the_new_scoped_api`` --
   unchanged from the original PR.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from paper_rag.config import AppConfig
from paper_rag.core import DeterministicHashEmbedder, VectorStore, chunk_paper, ingest_pdf
from paper_rag.db import (
    Database,
    JobsRepo,
    ProviderCallsRepo,
    SocraticSessionsRepo,
    SourceDocumentsRepo,
    ensure_bootstrap,
)
from paper_rag.gui import GuiDeps, create_app
from paper_rag.policy import PolicyEngine
from paper_rag.providers import GenerationRequest, GenerationResult, ProviderRegistry
from paper_rag.providers.retry import RetryPolicy
from paper_rag.retrieval import STATEMENTS_COLLECTION, TECHNIQUE_CARDS_COLLECTION, EmbeddingIndex

FIXTURES = Path(__file__).parent / "fixtures"

CFG = """
providers:
  fake: {{type: openai-compatible, base_url: http://localhost:1/v1, requires_api_key: false}}
models:
  fake/model: {{provider: fake, retention_class: local-only}}
tasks:
  ask: {{models: [fake/model]}}
  proof_guidance: {{models: [fake/model]}}
  formalization: {{models: [fake/model], require_tool_execution: false}}
chunking: {{size: 220, overlap: 30}}
retrieval: {{top_k: 5, embedder: test-hash}}
paths:
  db: {db_path}
  chroma: {chroma_path}
  raw_pdfs: {raw_path}
  golden: {golden_path}
  reports: {reports_path}
"""


class _FakeProvider:
    """No network, no sleeps -- a deterministic canned response per call."""

    def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
        if request.task == "proof_guidance":
            text = "What broad area does the goal suggest?"
        elif request.task == "formalization":
            step = request.metadata.get("formalization_step")
            if step == "interpretation":
                text = (
                    '{"informal_statement": "s", "hypotheses": [], '
                    '"conclusion": "c", "math_objects": []}'
                )
            else:
                text = "(fake formalization)"
        else:
            text = "(fake answer)"
        return GenerationResult(
            text=text,
            model_id=model_id,
            requested_model_id=model_id,
            provider="fake",
            input_tokens=1,
            output_tokens=1,
            stop_reason="stop",
            latency_ms=1,
            record_id=0,
            estimated_cost_usd=0.0,
        )


def _build_deps_and_client(tmp_path: Path) -> tuple[GuiDeps, TestClient]:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        CFG.format(
            db_path=tmp_path / "data.sqlite3",
            chroma_path=tmp_path / "chroma",
            raw_path=tmp_path / "raw",
            golden_path=tmp_path / "golden",
            reports_path=tmp_path / "reports",
        )
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "data.sqlite3")
    database.migrate()
    with database.connection() as conn:
        ids = ensure_bootstrap(conn, config)
    project_id = str(ids["project_id"])

    embedder = DeterministicHashEmbedder()
    store = VectorStore(tmp_path / "chroma", embedder)
    paper = ingest_pdf(FIXTURES / "category-theory.pdf")
    chunks = chunk_paper(paper, config.chunking)
    store.add_chunks(chunks)
    with database.connection() as conn:
        SourceDocumentsRepo(conn).upsert(
            collection_id=ids["default_collection_id"],
            external_id=paper.id,
            title=paper.title,
            content_hash=paper.content_hash,
            metadata={"authors": paper.authors, "source_path": str(paper.source_path)},
        )

    def provider_factory(
        prompt_version: str, selected_config: AppConfig, conn: sqlite3.Connection
    ) -> ProviderRegistry:
        return ProviderRegistry(
            selected_config,
            JobsRepo(conn),
            ProviderCallsRepo(conn),
            {"fake": _FakeProvider()},
            project_id=project_id,
            prompt_version=prompt_version,
            retry=RetryPolicy(max_attempts=1),
        )

    deps = GuiDeps(
        config=config,
        engine=PolicyEngine(config),
        provider_factory=provider_factory,
        database=database,
        store=store,
        statements_index=EmbeddingIndex(tmp_path / "chroma", embedder, STATEMENTS_COLLECTION),
        cards_index=EmbeddingIndex(tmp_path / "chroma", embedder, TECHNIQUE_CARDS_COLLECTION),
        project_id=project_id,
    )
    client = TestClient(create_app(deps))
    return deps, client


def _post(client: TestClient, url: str, data: dict[str, str]) -> object:
    payload = dict(data)
    payload.setdefault("csrf_token", client.app.state.csrf_token)  # type: ignore[attr-defined]
    return client.post(url, data=payload)


@pytest.mark.concurrency
def test_unique_key_race_has_exactly_one_constraint_winner_no_lock_errors(
    tmp_path: Path,
) -> None:
    """Required test #1 (plan doc): two barrier-synchronized writers racing on the
    same ``jobs`` unique key (``task_name``, ``idempotency_key``) on independent
    connections. Both are forced to observe "no existing row" before either writes,
    so the race is genuine, not incidental timing. The DB constraint -- not
    connection corruption -- resolves it: exactly one insert succeeds, the other
    raises a clean ``sqlite3.IntegrityError``, and busy_timeout means neither ever
    sees ``sqlite3.OperationalError: database is locked`` or hangs.
    """
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        CFG.format(
            db_path=tmp_path / "t.sqlite3",
            chroma_path=tmp_path / "c",
            raw_path=tmp_path / "r",
            golden_path=tmp_path / "g",
            reports_path=tmp_path / "rep",
        )
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "t.sqlite3")
    database.migrate()
    with database.connection() as boot:
        ids = ensure_bootstrap(boot, config)
    project_id = str(ids["project_id"])

    both_selected = threading.Barrier(2)
    outcomes: dict[int, str] = {}
    lock = threading.Lock()

    def racer(i: int) -> None:
        with database.connection() as conn:
            row = conn.execute(
                "SELECT id FROM jobs WHERE task_name=? AND idempotency_key=?",
                ("race-task", "race-key"),
            ).fetchone()
            # Both threads must observe the pre-write state before either writes,
            # so the second writer's constraint violation is a genuine race outcome,
            # not an artifact of one thread finishing before the other even started.
            both_selected.wait()
            assert row is None
            try:
                with conn:
                    conn.execute(
                        "INSERT INTO jobs (id, project_id, task_name, idempotency_key, "
                        "prompt_version, config_hash, input_content_hash) "
                        "VALUES (?, ?, 'race-task', 'race-key', 'v1', ?, ?)",
                        (f"job-{i}", project_id, "h" * 64, "i" * 64),
                    )
                with lock:
                    outcomes[i] = "committed"
            except sqlite3.IntegrityError:
                with lock:
                    outcomes[i] = "integrity_error"

    threads = [threading.Thread(target=racer, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert set(outcomes.values()) == {"committed", "integrity_error"}, outcomes
    with database.connection() as verify:
        rows = verify.execute("SELECT COUNT(*) FROM jobs WHERE task_name='race-task'").fetchone()[0]
    assert rows == 1


@pytest.mark.concurrency
def test_64_parallel_fake_requests_through_testclient_preserve_all_evidence(
    tmp_path: Path,
) -> None:
    """The rebuilt 64/64 merge gate (required test #2). 64 barrier-synchronized real
    HTTP requests through ``TestClient`` -- Ask, Socratic-start, and Formalize-start,
    each backed by the fake no-network provider -- all reach their intended success
    outcome (this is a positive proof: no request here is an expected refusal). Every
    job, session, turn, and provider-call row created by every request survives the
    concurrent run intact, and the database passes both PRAGMA invariants with no
    connection leak.
    """
    deps, client = _build_deps_and_client(tmp_path)

    n = 64
    kinds = ["ask", "socratic", "formalize"]
    barrier = threading.Barrier(n)
    results: dict[int, bool] = {}
    errors: list[BaseException] = []
    lock = threading.Lock()

    def fake_request(i: int) -> None:
        kind = kinds[i % 3]
        try:
            barrier.wait()  # all 64 begin their unit of work at the same instant
            if kind == "ask":
                resp = _post(
                    client,
                    "/ask",
                    {
                        "question": f"What does category {i} say?",
                        "mode": "baseline",
                        "collection": "",
                        "confirmed": "on",
                    },
                )
                ok = resp.status_code == 200 and "(fake answer)" in resp.text
            elif kind == "socratic":
                resp = _post(
                    client,
                    "/socratic/start",
                    {
                        "statement": f"Prove statement number {i}.",
                        "progress": "",
                        "confirmed": "on",
                    },
                )
                ok = resp.status_code == 200 and "N1" in resp.text
            else:
                resp = _post(
                    client,
                    "/formalize/start",
                    {
                        "statement": f"Every group of order {i} is trivial.",
                        "collection": "",
                        "confirmed": "on",
                    },
                )
                ok = resp.status_code == 200 and "INTERPRETATION_PROPOSED" in resp.text
            with lock:
                results[i] = ok
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=fake_request, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == [], f"unexpected errors: {errors!r}"
    assert len(results) == n
    assert all(results.values()), {i: ok for i, ok in results.items() if not ok}

    n_ask = sum(1 for i in range(n) if kinds[i % 3] == "ask")
    n_socratic = sum(1 for i in range(n) if kinds[i % 3] == "socratic")
    n_formalize = sum(1 for i in range(n) if kinds[i % 3] == "formalize")

    with deps.database.connection() as verify:
        socratic_sessions = verify.execute("SELECT COUNT(*) FROM socratic_sessions").fetchone()[0]
        socratic_turns = verify.execute("SELECT COUNT(*) FROM socratic_turns").fetchone()[0]
        formalization_sessions = verify.execute(
            "SELECT COUNT(*) FROM formalization_sessions"
        ).fetchone()[0]
        jobs = verify.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        provider_calls = verify.execute("SELECT COUNT(*) FROM provider_calls").fetchone()[0]
        integrity = verify.execute("PRAGMA integrity_check").fetchone()[0]
        fk_violations = verify.execute("PRAGMA foreign_key_check").fetchall()

    assert socratic_sessions == n_socratic
    assert socratic_turns == n_socratic  # one N1 turn per started session
    assert formalization_sessions == n_formalize
    assert jobs == n_ask + n_socratic + n_formalize  # one job per request's model call
    # S04: Socratic sessions with no validated scoped ProofUnit refuse before a model call.
    assert provider_calls == n_ask + n_formalize
    assert integrity == "ok"
    assert fk_violations == []

    # No connection leak: a brand-new connection acquires the write lock immediately.
    leak_probe = sqlite3.connect(deps.database.path, timeout=0)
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


@pytest.mark.concurrency
def test_concurrent_rollback_and_commit_are_isolated_across_two_live_connections(
    tmp_path: Path,
) -> None:
    """Required test #3 (plan doc), made genuinely concurrent per Sol's review: two
    connections are open *at the same time* (barrier 1 proves both are live before
    either has written anything), then both attempt their finalizing write at the
    same synchronized instant (barrier 2) -- not connection A closing and rolling
    back before connection B is even opened. SQLite allows only one writer at a
    time even in WAL mode, so whichever thread's write wins the race proceeds
    immediately and the other waits out its (generous) busy_timeout rather than
    raising ``OperationalError`` or hanging -- that serialization is the DB engine's
    job, not evidence of a sequential test. What this proves is connection
    isolation: connection A's exception-triggered rollback cannot erase or commit
    connection B's independently-finalized write, and vice versa.
    """
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        CFG.format(
            db_path=tmp_path / "t.sqlite3",
            chroma_path=tmp_path / "c",
            raw_path=tmp_path / "r",
            golden_path=tmp_path / "g",
            reports_path=tmp_path / "rep",
        )
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "t.sqlite3")
    database.migrate()
    with database.connection() as boot:
        ids = ensure_bootstrap(boot, config)
    project_id = str(ids["project_id"])

    both_live = threading.Barrier(2)
    finalize = threading.Barrier(2)
    errors: list[BaseException] = []

    def _insert(conn: sqlite3.Connection, key: str) -> None:
        conn.execute(
            "INSERT INTO jobs (id, project_id, task_name, idempotency_key, "
            "prompt_version, config_hash, input_content_hash) "
            "VALUES (?, ?, 't', ?, 'v1', ?, ?)",
            (key, project_id, key, "h" * 64, "i" * 64),
        )

    def rollback_path() -> None:
        try:
            with database.connection() as conn:
                both_live.wait()  # connection B is now open too; neither has written yet
                finalize.wait()  # both attempt their finalizing write at the same instant
                _insert(conn, "rollback-candidate")
                raise RuntimeError("connection A fails right after its own write")
        except RuntimeError:
            pass
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def commit_path() -> None:
        try:
            with database.connection() as conn:
                both_live.wait()  # connection A is now open too; neither has written yet
                finalize.wait()  # both attempt their finalizing write at the same instant
                _insert(conn, "commit-candidate")
                conn.commit()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    ta = threading.Thread(target=rollback_path)
    tb = threading.Thread(target=commit_path)
    ta.start()
    tb.start()
    ta.join(timeout=30)
    tb.join(timeout=30)
    assert not ta.is_alive() and not tb.is_alive(), "concurrent rollback/commit test hung"

    assert errors == [], f"unexpected errors (no OperationalError/hang expected): {errors!r}"
    with database.connection() as verify:
        rows = {
            row["idempotency_key"] for row in verify.execute("SELECT idempotency_key FROM jobs")
        }
    assert rows == {"commit-candidate"}, (
        "connection A's own write should have rolled back on its own raise; "
        "connection B's independently-finalized commit, live at the same time and "
        f"finalizing at the same synchronized instant, must survive untouched (found {rows!r})"
    )


@pytest.mark.security_regression
def test_cross_project_session_lookup_fails_closed_under_the_new_scoped_api(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        CFG.format(
            db_path=tmp_path / "t.sqlite3",
            chroma_path=tmp_path / "c",
            raw_path=tmp_path / "r",
            golden_path=tmp_path / "g",
            reports_path=tmp_path / "rep",
        )
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "t.sqlite3")
    database.migrate()
    with database.connection() as conn:
        ids = ensure_bootstrap(conn, config)
        (project_id,) = (str(ids["project_id"]),)
        (user_id,) = conn.execute("SELECT id FROM users LIMIT 1").fetchone()
        other_project_id = "other-project-id"
        with conn:
            conn.execute(
                "INSERT INTO projects (id, user_id, name) VALUES (?, ?, ?)",
                (other_project_id, user_id, "other-project"),
            )
        sessions = SocraticSessionsRepo(conn)
        session_id = sessions.create(project_id=project_id, statement="s", user_progress="")
        assert sessions.get_for_project(session_id, project_id) is not None
        assert sessions.get_for_project(session_id, other_project_id) is None
