"""spec §13.2 — persistence."""

import json
import sqlite3
from pathlib import Path

import pytest

from paper_rag.config import AppConfig
from paper_rag.db import (
    Database,
    EvaluationExamplesRepo,
    EvaluationRunsRepo,
    JobsRepo,
    ProviderCallsRepo,
    SourceDocumentsRepo,
    ensure_bootstrap,
)

CFG = """
providers:
  local: {type: openai-compatible, base_url: http://localhost:8000/v1, requires_api_key: false}
models:
  local/llama: {provider: local, retention_class: local-only}
tasks:
  ask: {models: [local/llama]}
collections:
  private-notes: {allowed_retention_classes: [local-only]}
"""


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    p = tmp_path / "config.yaml"
    p.write_text(CFG)
    return AppConfig.load(p, env={})


@pytest.fixture
def db(tmp_path: Path) -> Database:
    d = Database(tmp_path / "sub" / "t.sqlite3")  # configurable path, created on demand
    d.migrate()
    return d


def test_migrate_from_empty_then_idempotent(tmp_path: Path) -> None:
    d = Database(tmp_path / "t.sqlite3")
    assert d.migrate() == ["0001_init", "0002_eval_provenance"]
    assert d.migrate() == []


def test_foreign_keys_enforced(db: Database) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        db.connect().execute(
            "INSERT INTO projects (id, user_id, name) VALUES ('p1', 'ghost-user', 'x')"
        )


def test_bootstrap_idempotent_and_syncs_collections(db: Database, config: AppConfig) -> None:
    ids1 = ensure_bootstrap(db.connect(), config)
    ids2 = ensure_bootstrap(db.connect(), config)
    assert ids1 == ids2
    rows = list(
        db.connect().execute("SELECT name, allowed_retention_classes_json FROM collections")
    )
    by_name = {r["name"]: r for r in rows}
    assert "default" in by_name and "private-notes" in by_name
    assert json.loads(by_name["private-notes"]["allowed_retention_classes_json"]) == ["local-only"]


def test_source_documents_upsert_idempotent(db: Database, config: AppConfig) -> None:
    ids = ensure_bootstrap(db.connect(), config)
    repo = SourceDocumentsRepo(db.connect())
    a = repo.upsert(
        collection_id=ids["default_collection_id"],
        external_id="abc123",
        title="T",
        content_hash="c" * 64,
        metadata={"authors": ["Ada"]},
    )
    b = repo.upsert(
        collection_id=ids["default_collection_id"],
        external_id="abc123",
        title="T2",
        content_hash="c" * 64,
    )
    assert a == b
    assert len(repo.list_all()) == 1
    assert repo.get_by_external_id("abc123")["title"] == "T2"


def test_jobs_idempotency_constraint(db: Database, config: AppConfig) -> None:
    ids = ensure_bootstrap(db.connect(), config)
    jobs = JobsRepo(db.connect())
    kw = dict(
        project_id=ids["project_id"],
        task_name="ask",
        idempotency_key="k1",
        requested_model_id="local/llama",
        prompt_version="v1",
        config_hash="h" * 64,
        input_content_hash="i" * 64,
    )
    job1, created1 = jobs.get_or_create(**kw)
    job2, created2 = jobs.get_or_create(**kw)
    assert created1 and not created2 and job1 == job2
    # UNIQUE(task_name, idempotency_key) also enforced at the SQL level
    with pytest.raises(sqlite3.IntegrityError):
        db.connect().execute(
            "INSERT INTO jobs (id, project_id, task_name, idempotency_key, prompt_version, "
            "config_hash, input_content_hash) VALUES ('j2', ?, 'ask', 'k1', 'v1', 'h', 'i')",
            (ids["project_id"],),
        )
    jobs.finish(job1, status="succeeded", effective_model_id="local/llama")
    row = jobs.get(job1)
    assert row["status"] == "succeeded" and row["finished_at"]


def test_provider_calls_roundtrip_with_unknown_cost(db: Database, config: AppConfig) -> None:
    ids = ensure_bootstrap(db.connect(), config)
    jobs = JobsRepo(db.connect())
    job_id, _ = jobs.get_or_create(
        project_id=ids["project_id"],
        task_name="ask",
        idempotency_key="k2",
        requested_model_id="local/llama",
        prompt_version="v1",
        config_hash="h" * 64,
        input_content_hash="i" * 64,
    )
    calls = ProviderCallsRepo(db.connect())
    cid = calls.insert(
        job_id=job_id,
        provider_name="local",
        protocol="openai-compatible",
        requested_model_id="local/llama",
        effective_model_id="llama",
        status="ok",
        input_tokens=None,
        output_tokens=None,
        estimated_cost_usd=None,  # unknown cost -> null
        pricing_snapshot=None,
        latency_ms=42,
        fallback_used=False,
        response_metadata={"cost_unknown_reason": "no pricing snapshot in config"},
    )
    row = calls.get(cid)
    assert row["estimated_cost_usd"] is None and row["input_tokens"] is None
    assert "no pricing snapshot" in row["response_metadata_json"]
    assert len(calls.list_for_job(job_id)) == 1


def test_evaluation_examples_idempotent_import(db: Database) -> None:
    repo = EvaluationExamplesRepo(db.connect())
    kw = dict(
        example_id="analogy-001",
        dataset_name="analogies",
        dataset_version="v0",
        split="dev",
        example_type="analogy",
        payload_json='{"a": 1}',
        content_hash="x1",
    )
    assert repo.upsert_idempotent(**kw) == "inserted"
    assert repo.upsert_idempotent(**kw) == "unchanged"
    assert repo.upsert_idempotent(**{**kw, "content_hash": "x2"}) == "conflict"
    assert len(repo.list_dataset("analogies", "v0")) == 1


def test_evaluation_runs_roundtrip_and_resume(db: Database) -> None:
    runs = EvaluationRunsRepo(db.connect())
    run_id = runs.create(
        dataset_name="analogies",
        dataset_version="v0",
        task_name="retrieval-baseline",
        config_hash="h" * 64,
        prompt_version="v1",
        requested_models=[],
    )
    resumable = runs.find_resumable("analogies", "v0", "retrieval-baseline", "h" * 64, "v1")
    assert resumable is not None and resumable["id"] == run_id
    runs.add_result(
        run_id=run_id,
        example_id="analogy-001",
        rank=1,
        candidate_id="p:0001",
        candidate_source_id="p",
        score=0.9,
        signal="baseline_v0",
    )
    assert runs.example_ids_with_results(run_id) == {"analogy-001"}
    runs.finish(run_id, status="ok", summary_metrics_json='{"hit_at_5": 1.0}')
    row = runs.get(run_id)
    assert row["status"] == "ok" and row["fallback_disabled"] == 1
    assert runs.find_resumable("analogies", "v0", "retrieval-baseline", "h" * 64, "v1") is None


def test_evaluation_resume_requires_same_prompt_version(db: Database) -> None:
    runs = EvaluationRunsRepo(db.connect())
    run_id = runs.create(
        dataset_name="analogies",
        dataset_version="v0",
        task_name="retrieval-baseline",
        config_hash="h" * 64,
        prompt_version="prompt-v1",
        requested_models=[],
    )
    assert (
        runs.find_resumable("analogies", "v0", "retrieval-baseline", "h" * 64, "prompt-v1")["id"]
        == run_id
    )
    assert (
        runs.find_resumable("analogies", "v0", "retrieval-baseline", "h" * 64, "prompt-v2") is None
    )
