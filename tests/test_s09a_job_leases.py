"""S09A adversarial tests for durable, fenced generation ownership."""

from __future__ import annotations

import shutil
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from paper_rag.config import AppConfig
from paper_rag.db import Database, GenerationResultsRepo, JobsRepo, ensure_bootstrap

CFG = """
providers:
  local: {type: openai-compatible, base_url: http://localhost:8000/v1, requires_api_key: false}
models:
  local/llama: {provider: local, retention_class: local-only}
tasks:
  ask: {models: [local/llama]}
"""


@pytest.fixture
def seeded(tmp_path: Path) -> tuple[Database, str]:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(CFG)
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "jobs.sqlite3", busy_timeout_ms=10_000)
    database.migrate()
    project_id = ensure_bootstrap(database.connect(), config)["project_id"]
    return database, project_id


def _claim(
    repo: JobsRepo,
    project_id: str,
    *,
    owner: str,
    action_id: str = "turn-1",
    key: str = "same-key",
    now_s: float = 100.0,
    input_hash: str = "a" * 64,
    config_hash: str = "b" * 64,
    model_hash: str = "c" * 64,
    source_hash: str = "d" * 64,
):
    return repo.claim_generation(
        project_id=project_id,
        task_name="ask",
        idempotency_key=key,
        session_scope="project",
        session_id=project_id,
        action_scope="turn",
        action_id=action_id,
        canonical_input_hash=input_hash,
        config_hash=config_hash,
        model_hash=model_hash,
        source_hash=source_hash,
        retention_owner_kind="action",
        retention_owner_id=action_id,
        lease_owner=owner,
        now_s=now_s,
        lease_duration_s=30.0,
    )


@pytest.mark.security_regression
def test_migration_0008_preserves_historical_jobs_and_fails_closed(tmp_path: Path) -> None:
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    old_migrations = tmp_path / "old-migrations"
    old_migrations.mkdir()
    for path in sorted(migrations.glob("000[1-7]_*.sql")):
        shutil.copyfile(path, old_migrations / path.name)

    path = tmp_path / "historical.sqlite3"
    old = Database(path, migrations_dir=old_migrations)
    old.migrate()
    conn = old.connect()
    conn.execute("INSERT INTO users (id, display_name) VALUES ('u', 'u')")
    conn.execute("INSERT INTO projects (id, user_id, name) VALUES ('p', 'u', 'p')")
    conn.execute(
        "INSERT INTO jobs (id, project_id, task_name, idempotency_key, prompt_version, "
        "config_hash, input_content_hash) VALUES "
        "('old-job', 'p', 'ask', 'old-key', 'v1', ?, ?)",
        ("c" * 64, "i" * 64),
    )
    conn.execute(
        "INSERT INTO provider_calls (job_id, provider_name, protocol, requested_model_id, "
        "status) VALUES ('old-job', 'local', 'openai-compatible', 'local/llama', 'ok')"
    )
    conn.commit()
    old.close()

    upgraded = Database(path, migrations_dir=migrations)
    assert upgraded.migrate() == ["0008_job_execution_leases"]
    row = upgraded.connect().execute("SELECT * FROM jobs WHERE id='old-job'").fetchone()
    assert row is not None
    assert row["execution_state"] == "indeterminate"
    assert row["action_scope"] == "legacy"
    assert row["action_id"] == ""
    assert upgraded.connect().execute("PRAGMA foreign_key_check").fetchall() == []
    assert upgraded.connect().execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert (
        upgraded.connect().execute("SELECT job_id FROM provider_calls").fetchone()[0] == "old-job"
    )


@pytest.mark.concurrency
def test_thirty_two_synchronized_claimers_yield_one_lease(seeded: tuple[Database, str]) -> None:
    database, project_id = seeded
    barrier = threading.Barrier(32)

    def run(index: int):
        with database.connection() as conn:
            barrier.wait(timeout=5)
            return _claim(JobsRepo(conn), project_id, owner=f"worker-{index}")

    with ThreadPoolExecutor(max_workers=32) as pool:
        claims = list(pool.map(run, range(32)))

    winners = [claim for claim in claims if claim.acquired]
    assert len(winners) == 1
    assert {claim.job_id for claim in claims} == {winners[0].job_id}
    with database.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM job_execution_attempts").fetchone()[0] == 1
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        plan = " ".join(
            str(row["detail"])
            for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM jobs WHERE project_id=? "
                "AND session_scope=? AND session_id=? ORDER BY started_at, id",
                (project_id, "project", project_id),
            )
        )
        assert "jobs_session_scope_idx" in plan


@pytest.mark.security_regression
def test_lease_renewal_expiry_fencing_and_indeterminate_recovery(
    seeded: tuple[Database, str],
) -> None:
    database, project_id = seeded
    repo = JobsRepo(database.connect())
    first = _claim(repo, project_id, owner="worker-a")
    assert first.acquired and first.attempt_number == 1 and first.fencing_token == 1
    assert repo.renew_lease(first.job_id, "worker-a", 1, now_s=110, lease_duration_s=30)
    assert not _claim(repo, project_id, owner="worker-b", now_s=120).acquired

    # An expired pre-send lease is safely reclaimable with a new fence.
    second = _claim(repo, project_id, owner="worker-b", now_s=141)
    assert second.acquired and second.attempt_number == 2 and second.fencing_token == 2
    attempts = list(
        database.connect().execute(
            "SELECT attempt_number, fencing_token, state FROM job_execution_attempts "
            "WHERE job_id=? ORDER BY attempt_number",
            (first.job_id,),
        )
    )
    assert [(row["attempt_number"], row["fencing_token"], row["state"]) for row in attempts] == [
        (1, 1, "fenced"),
        (2, 2, "leased"),
    ]
    assert not repo.mark_in_flight(first.job_id, "worker-a", 1, now_s=142)
    assert repo.mark_in_flight(second.job_id, "worker-b", 2, now_s=142)
    assert not GenerationResultsRepo(database.connect()).commit(
        job_id=first.job_id,
        lease_owner="worker-a",
        fencing_token=1,
        now_s=143,
        result_content="stale",
        result_metadata={},
    )

    # Once a send may have happened, expiry is ambiguous and never auto-reclaimed.
    third = _claim(repo, project_id, owner="worker-c", now_s=172)
    assert not third.acquired and third.state == "indeterminate"
    assert not repo.reject(second.job_id, "worker-b", 2, now_s=173, error_code="late")
    assert (
        database.connect()
        .execute(
            "SELECT state FROM job_execution_attempts WHERE job_id=? AND attempt_number=2",
            (second.job_id,),
        )
        .fetchone()[0]
        == "indeterminate"
    )

    rejected = _claim(repo, project_id, owner="rejector", action_id="turn-reject")
    assert rejected.acquired
    assert repo.reject(
        rejected.job_id,
        "rejector",
        rejected.fencing_token,
        now_s=101,
        error_code="policy_refusal",
    )
    assert (
        _claim(repo, project_id, owner="other", action_id="turn-reject", now_s=200).state
        == "rejected"
    )


@pytest.mark.security_regression
def test_hash_collisions_reject_but_projects_are_independent(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(CFG)
    database = Database(tmp_path / "scope.sqlite3")
    database.migrate()
    conn = database.connect()
    conn.execute("INSERT INTO users (id, display_name) VALUES ('u', 'u')")
    conn.execute("INSERT INTO projects (id, user_id, name) VALUES ('p1', 'u', 'p1')")
    conn.execute("INSERT INTO projects (id, user_id, name) VALUES ('p2', 'u', 'p2')")
    conn.commit()

    one = _claim(JobsRepo(conn), "p1", owner="one")
    two = _claim(JobsRepo(conn), "p2", owner="two")
    assert one.acquired and two.acquired and one.job_id != two.job_id
    for changed in (
        {"input_hash": "e" * 64},
        {"config_hash": "e" * 64},
        {"model_hash": "e" * 64},
        {"source_hash": "e" * 64},
    ):
        with pytest.raises(ValueError, match="identity collision"):
            _claim(JobsRepo(conn), "p1", owner="other", **changed)


@pytest.mark.security_regression
def test_result_requires_active_fence_and_owner_purge_breaks_replay(
    seeded: tuple[Database, str],
) -> None:
    database, project_id = seeded
    jobs = JobsRepo(database.connect())
    results = GenerationResultsRepo(database.connect())
    claim = _claim(jobs, project_id, owner="worker")
    assert jobs.mark_in_flight(claim.job_id, "worker", claim.fencing_token, now_s=101)

    with pytest.raises(sqlite3.IntegrityError, match="active fenced attempt"):
        database.connect().execute(
            "INSERT INTO generation_results (id, job_id, attempt_number, fencing_token, "
            "canonical_input_hash, config_hash, model_hash, source_hash, "
            "retention_owner_kind, retention_owner_id, result_content, "
            "result_content_hash, metadata_json, created_at) "
            "VALUES ('forged', ?, 1, 1, ?, ?, ?, ?, 'action', 'turn-1', "
            "'forged', ?, '{}', 101)",
            (
                claim.job_id,
                "a" * 64,
                "b" * 64,
                "e" * 64,
                "d" * 64,
                "f" * 64,
            ),
        )
    database.connect().rollback()

    assert not results.commit(
        job_id=claim.job_id,
        lease_owner="stale",
        fencing_token=claim.fencing_token,
        now_s=102,
        result_content="must not persist",
        result_metadata={"finish": "stop"},
    )
    assert results.commit(
        job_id=claim.job_id,
        lease_owner="worker",
        fencing_token=claim.fencing_token,
        now_s=102,
        result_content="bounded result",
        result_metadata={"finish": "stop"},
    )
    live = results.get_live_for_job(claim.job_id)
    assert live is not None and live["result_content"] == "bounded result"
    assert (
        database.connect()
        .execute(
            "SELECT state FROM job_execution_attempts WHERE job_id=?",
            (claim.job_id,),
        )
        .fetchone()[0]
        == "succeeded"
    )

    assert results.purge_owner("action", "turn-1", now_s=103) == 1
    assert results.get_live_for_job(claim.job_id) is None
    row = jobs.get(claim.job_id)
    assert row is not None and row["execution_state"] == "result_purged"

    # The same prompt under a new durable action is independent and can claim once.
    fresh = _claim(jobs, project_id, owner="new", action_id="turn-2")
    assert fresh.acquired and fresh.job_id != claim.job_id
    tombstone = (
        database.connect()
        .execute(
            "SELECT result_content, metadata_json, tombstoned_at FROM generation_results "
            "WHERE job_id=?",
            (claim.job_id,),
        )
        .fetchone()
    )
    assert tombstone["result_content"] is None
    assert tombstone["metadata_json"] == "{}"
    assert tombstone["tombstoned_at"] is not None


def test_generation_result_database_bounds(seeded: tuple[Database, str]) -> None:
    database, project_id = seeded
    jobs = JobsRepo(database.connect())
    results = GenerationResultsRepo(database.connect())
    claim = _claim(jobs, project_id, owner="worker")
    assert jobs.mark_in_flight(claim.job_id, "worker", claim.fencing_token, now_s=101)
    with pytest.raises((ValueError, sqlite3.IntegrityError), match="result|CHECK"):
        results.commit(
            job_id=claim.job_id,
            lease_owner="worker",
            fencing_token=claim.fencing_token,
            now_s=102,
            result_content="x" * (1_048_576 + 1),
            result_metadata={},
        )
