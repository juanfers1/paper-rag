"""spec §13.2 — persistence."""

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from paper_rag.collection_scope import resolve_collection_scope
from paper_rag.config import AppConfig
from paper_rag.db import (
    CompilerRunsRepo,
    Database,
    EvaluationExamplesRepo,
    EvaluationRunsRepo,
    FormalizationSessionsRepo,
    JobsRepo,
    ProofUnitsRepo,
    ProviderCallsRepo,
    SocraticSessionsRepo,
    SocraticTurnsRepo,
    SourceDocumentsRepo,
    TechniqueCardsRepo,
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
    assert d.migrate() == [
        "0001_init",
        "0002_eval_provenance",
        "0003_proof_units",
        "0004_lexical_index",
        "0005_socratic_sessions",
        "0006_formalization",
        "0007_proof_audit_evidence",
        "0008_job_execution_leases",
    ]
    assert d.migrate() == []
    # chunk_fts accepts the ADR-018 delete-then-insert idiom and BM25 queries.
    conn = d.connect()
    conn.execute(
        "INSERT INTO chunk_fts (chunk_id, paper_id, chunk_index, start_index, "
        "parser_version, text) VALUES ('p:0000', 'p', 0, 0, 'v0', 'hello world')"
    )
    rows = conn.execute(
        "SELECT chunk_id FROM chunk_fts WHERE chunk_fts MATCH ? ORDER BY bm25(chunk_fts)",
        ('"hello"',),
    ).fetchall()
    assert [row["chunk_id"] for row in rows] == ["p:0000"]


def test_migrate_pr0_database_to_pr1(tmp_path: Path) -> None:
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    pr0_migrations = tmp_path / "pr0-migrations"
    pr0_migrations.mkdir()
    for name in ("0001_init.sql", "0002_eval_provenance.sql"):
        shutil.copyfile(migrations / name, pr0_migrations / name)
    path = tmp_path / "upgrade.sqlite3"
    old = Database(path, migrations_dir=pr0_migrations)
    assert old.migrate() == ["0001_init", "0002_eval_provenance"]
    old.close()
    upgraded = Database(path, migrations_dir=migrations)
    assert upgraded.migrate() == [
        "0003_proof_units",
        "0004_lexical_index",
        "0005_socratic_sessions",
        "0006_formalization",
        "0007_proof_audit_evidence",
        "0008_job_execution_leases",
    ]
    assert upgraded.connect().execute("SELECT COUNT(*) FROM proof_units").fetchone()[0] == 0


def test_migrate_pr1_database_to_pr2(tmp_path: Path) -> None:
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    pr1_migrations = tmp_path / "pr1-migrations"
    pr1_migrations.mkdir()
    for name in ("0001_init.sql", "0002_eval_provenance.sql", "0003_proof_units.sql"):
        shutil.copyfile(migrations / name, pr1_migrations / name)
    path = tmp_path / "upgrade.sqlite3"
    old = Database(path, migrations_dir=pr1_migrations)
    assert old.migrate() == ["0001_init", "0002_eval_provenance", "0003_proof_units"]
    old.close()
    upgraded = Database(path, migrations_dir=migrations)
    assert upgraded.migrate() == [
        "0004_lexical_index",
        "0005_socratic_sessions",
        "0006_formalization",
        "0007_proof_audit_evidence",
        "0008_job_execution_leases",
    ]
    table = (
        upgraded.connect()
        .execute("SELECT name FROM sqlite_master WHERE type='table' AND name='chunk_fts'")
        .fetchone()
    )
    assert table is not None


def test_migrate_pr2_database_to_pr3(tmp_path: Path) -> None:
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    pr2_migrations = tmp_path / "pr2-migrations"
    pr2_migrations.mkdir()
    for name in (
        "0001_init.sql",
        "0002_eval_provenance.sql",
        "0003_proof_units.sql",
        "0004_lexical_index.sql",
    ):
        shutil.copyfile(migrations / name, pr2_migrations / name)
    path = tmp_path / "upgrade.sqlite3"
    old = Database(path, migrations_dir=pr2_migrations)
    assert old.migrate() == [
        "0001_init",
        "0002_eval_provenance",
        "0003_proof_units",
        "0004_lexical_index",
    ]
    old.close()

    upgraded = Database(path, migrations_dir=migrations)
    assert upgraded.migrate() == [
        "0005_socratic_sessions",
        "0006_formalization",
        "0007_proof_audit_evidence",
        "0008_job_execution_leases",
    ]
    tables = {
        row["name"]
        for row in upgraded.connect().execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"socratic_sessions", "socratic_turns"} <= tables


def test_migrate_pr3_database_to_pr4(tmp_path: Path) -> None:
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    pr3_migrations = tmp_path / "pr3-migrations"
    pr3_migrations.mkdir()
    for name in (
        "0001_init.sql",
        "0002_eval_provenance.sql",
        "0003_proof_units.sql",
        "0004_lexical_index.sql",
        "0005_socratic_sessions.sql",
    ):
        shutil.copyfile(migrations / name, pr3_migrations / name)
    path = tmp_path / "upgrade.sqlite3"
    old = Database(path, migrations_dir=pr3_migrations)
    assert old.migrate() == [
        "0001_init",
        "0002_eval_provenance",
        "0003_proof_units",
        "0004_lexical_index",
        "0005_socratic_sessions",
    ]
    old.close()

    upgraded = Database(path, migrations_dir=migrations)
    assert upgraded.migrate() == [
        "0006_formalization",
        "0007_proof_audit_evidence",
        "0008_job_execution_leases",
    ]
    tables = {
        row["name"]
        for row in upgraded.connect().execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"formalization_sessions", "compiler_runs"} <= tables


@pytest.mark.security_regression
def test_migration_0007_marks_historical_compiler_runs_audit_incomplete(
    tmp_path: Path, config: AppConfig
) -> None:
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    pre_s05 = tmp_path / "pre-s05-migrations"
    pre_s05.mkdir()
    for name in (
        "0001_init.sql",
        "0002_eval_provenance.sql",
        "0003_proof_units.sql",
        "0004_lexical_index.sql",
        "0005_socratic_sessions.sql",
        "0006_formalization.sql",
    ):
        shutil.copyfile(migrations / name, pre_s05 / name)

    path = tmp_path / "historical.sqlite3"
    old = Database(path, migrations_dir=pre_s05)
    old.migrate()
    ids = ensure_bootstrap(old.connect(), config)
    session_id = FormalizationSessionsRepo(old.connect()).create(
        project_id=ids["project_id"], statement_text="True"
    )
    job_id, _ = JobsRepo(old.connect()).get_or_create(
        project_id=ids["project_id"],
        task_name="formalization",
        idempotency_key="historical-run",
        requested_model_id=None,
        prompt_version="statement_v1",
        config_hash=config.config_hash,
        input_content_hash="h" * 64,
    )
    old.connect().execute(
        "INSERT INTO compiler_runs (session_id, job_id, toolchain_id, "
        "submitted_source_hash, compiled_source_hash, exit_code, timed_out, "
        "target_declaration_exists, unsolved_goals, transitive_axioms_json) "
        "VALUES (?, ?, ?, ?, ?, 0, 0, 1, 0, '[]')",
        (session_id, job_id, "lean#old", "s" * 64, "s" * 64),
    )
    old.connect().commit()
    old.close()

    upgraded = Database(path, migrations_dir=migrations)
    assert upgraded.migrate() == ["0007_proof_audit_evidence", "0008_job_execution_leases"]
    row = upgraded.connect().execute("SELECT * FROM compiler_runs").fetchone()
    assert row["audit_status"] == "incomplete"
    assert row["audit_format_version"] is None
    assert row["audit_envelope_json"] is None
    assert row["audit_attempt_id"] is None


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


@pytest.mark.security_regression
def test_bootstrap_preserves_explicit_empty_policy_as_deny_all_not_none(
    tmp_path: Path,
) -> None:
    """[P1, ADR-042] `allowed_models: []` / `allowed_retention_classes: []` are an explicit
    deny-all policy, distinct from the unset/unrestricted `None` a collection gets when the
    config declares no policy at all. A truthy check on the list before serializing it
    (`if ccfg.allowed_models else None`) collapses the two: `ensure_bootstrap` must persist
    `[]` as the JSON string `"[]"`, never SQL NULL, and `resolve_collection_scope` must resolve
    it back to an empty tuple, never `None`."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
providers:
  local: {type: openai-compatible, base_url: http://localhost:8000/v1, requires_api_key: false}
models:
  local/llama: {provider: local, retention_class: local-only}
tasks:
  ask: {models: [local/llama]}
collections:
  locked-down:
    allowed_models: []
    allowed_retention_classes: []
"""
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "empty-policy.sqlite3")
    database.migrate()
    conn = database.connect()
    ids = ensure_bootstrap(conn, config)

    row = conn.execute(
        "SELECT allowed_models_json, allowed_retention_classes_json FROM collections "
        "WHERE project_id=? AND name='locked-down'",
        (ids["project_id"],),
    ).fetchone()
    assert row["allowed_models_json"] == "[]"
    assert row["allowed_retention_classes_json"] == "[]"

    scope = resolve_collection_scope(
        conn, project_id=ids["project_id"], collection_name="locked-down"
    )
    assert scope.allowed_models == ()
    assert scope.allowed_retention_classes == ()
    assert scope.allowed_models is not None
    assert scope.allowed_retention_classes is not None

    # Idempotent re-run (an UPDATE, not an INSERT) must not regress the same policy back to NULL.
    ensure_bootstrap(conn, config)
    row2 = conn.execute(
        "SELECT allowed_models_json FROM collections WHERE project_id=? AND name='locked-down'",
        (ids["project_id"],),
    ).fetchone()
    assert row2["allowed_models_json"] == "[]"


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
    # S09A's project/action-scoped identity is also enforced at the SQL level.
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


def test_socratic_sessions_and_turns_roundtrip(db: Database, config: AppConfig) -> None:
    ids = ensure_bootstrap(db.connect(), config)
    sessions = SocraticSessionsRepo(db.connect())
    turns = SocraticTurnsRepo(db.connect())
    jobs = JobsRepo(db.connect())

    session_id = sessions.create(
        project_id=ids["project_id"],
        statement="Prove every finite subgroup is cyclic.",
        user_progress="I tried induction.",
        collection="private-notes",
    )
    job_id, _ = jobs.get_or_create(
        project_id=ids["project_id"],
        task_name="proof_guidance",
        idempotency_key="hint-key",
        requested_model_id="local/llama",
        prompt_version="hint_v1_n1",
        config_hash="h" * 64,
        input_content_hash="i" * 64,
    )
    turn_id, created = turns.add(
        session_id=session_id,
        level=1,
        hint_text="What structure does finiteness give you?",
        job_id=job_id,
        guard_passed=False,
        guard_violations=[{"check": "technique_name", "level": 1, "detail": "mentioned induction"}],
        retrieval_context_ids=["pu-1", "pu-2"],
    )
    same_turn_id, created_again = turns.add(
        session_id=session_id,
        level=1,
        hint_text="ignored duplicate",
        job_id=job_id,
        guard_passed=True,
        guard_violations=[],
        retrieval_context_ids=[],
    )

    assert created and not created_again and same_turn_id == turn_id
    turn = turns.get(turn_id)
    assert turn is not None
    assert json.loads(turn["guard_violations_json"])[0]["check"] == "technique_name"
    assert json.loads(turn["retrieval_context_ids_json"]) == ["pu-1", "pu-2"]
    sessions.mark_unblocked(session_id, 1, "The question exposed the missing invariant.")
    session = sessions.get(session_id)
    assert session is not None
    assert session["status"] == "unblocked"
    assert session["unlock_level"] == 1
    assert len(sessions.list_all(project_id=ids["project_id"])) == 1
    assert [row["id"] for row in turns.list_for_session(session_id)] == [turn_id]


def test_formalization_sessions_and_compiler_runs_roundtrip(
    db: Database, config: AppConfig
) -> None:
    ids = ensure_bootstrap(db.connect(), config)
    sessions = FormalizationSessionsRepo(db.connect())
    runs = CompilerRunsRepo(db.connect())
    jobs = JobsRepo(db.connect())

    session_id = sessions.create(
        project_id=ids["project_id"],
        statement_text="Every finite subgroup of a field's multiplicative group is cyclic.",
        collection="private-notes",
    )
    session = sessions.get(session_id)
    assert session is not None
    assert session["status"] == "DRAFT"

    sessions.set_interpretation(
        session_id,
        status="INTERPRETATION_PROPOSED",
        interpretation_json=json.dumps({"conclusion": "cyclic"}),
    )
    assert sessions.get(session_id)["status"] == "INTERPRETATION_PROPOSED"

    sessions.set_interpretation(
        session_id,
        status="INTERPRETATION_CONFIRMED",
        interpretation_json=json.dumps({"conclusion": "cyclic", "confirmed": True}),
    )
    sessions.set_generated_statement(
        session_id,
        status="STATEMENT_GENERATED",
        generated_statement_json=json.dumps({"lean_source": "theorem t : True := sorry"}),
    )
    assert sessions.get(session_id)["status"] == "STATEMENT_GENERATED"

    job_id, _ = jobs.get_or_create(
        project_id=ids["project_id"],
        task_name="formalization",
        idempotency_key="compile-key",
        requested_model_id=None,
        prompt_version="statement_v1",
        config_hash=config.config_hash,
        input_content_hash="i" * 64,
    )
    run_id = runs.insert(
        session_id=session_id,
        job_id=job_id,
        toolchain_id="leanprover/lean4:v4.25.0#deadbeef",
        submitted_source_hash="s" * 64,
        compiled_source_hash="s" * 64,
        exit_code=0,
        timed_out=False,
        target_declaration_exists=True,
        unsolved_goals=0,
        transitive_axioms=["sorryAx"],
        stdout="",
        stderr="",
        duration_ms=42,
    )
    run = runs.get(run_id)
    assert run is not None
    assert json.loads(run["transitive_axioms_json"]) == ["sorryAx"]
    assert len(runs.list_for_session(session_id)) == 1

    sessions.set_elaborated(session_id, toolchain_id="leanprover/lean4:v4.25.0#deadbeef")
    row = sessions.get(session_id)
    assert row["status"] == "STATEMENT_ELABORATED"
    assert row["toolchain_id"] == "leanprover/lean4:v4.25.0#deadbeef"

    with pytest.raises(sqlite3.IntegrityError):
        db.connect().execute(
            "UPDATE formalization_sessions SET status='PROOF_VERIFIED' WHERE id=?",
            (session_id,),
        )


def test_formalization_session_set_failed_records_error(db: Database, config: AppConfig) -> None:
    ids = ensure_bootstrap(db.connect(), config)
    sessions = FormalizationSessionsRepo(db.connect())
    session_id = sessions.create(
        project_id=ids["project_id"],
        statement_text="An underspecified claim.",
    )
    sessions.set_failed(
        session_id,
        error_code="SessionCostCapExceeded",
        error_message="session cost cap $1.00 would be exceeded",
    )
    row = sessions.get(session_id)
    assert row["status"] == "FAILED"
    assert row["error_code"] == "SessionCostCapExceeded"
    with pytest.raises(KeyError):
        sessions.set_failed("ghost", error_code="X", error_message="y")


def test_proof_units_and_technique_cards_roundtrip(db: Database, config: AppConfig) -> None:
    ids = ensure_bootstrap(db.connect(), config)
    document_id = SourceDocumentsRepo(db.connect()).upsert(
        collection_id=ids["default_collection_id"],
        external_id="paper-1",
        title="Proofs",
        content_hash="c" * 64,
    )
    job_id, _ = JobsRepo(db.connect()).get_or_create(
        project_id=ids["project_id"],
        task_name="segmentation",
        idempotency_key="segment-key",
        requested_model_id="local/llama",
        prompt_version="seg_v1",
        config_hash="h" * 64,
        input_content_hash="c" * 64,
    )
    units = ProofUnitsRepo(db.connect())
    unit_args = {
        "unit_id": "pu-1234567890abcdef",
        "source_document_id": document_id,
        "paper_id": "paper-1",
        "statement_text": "Theorem.",
        "proof_text": "Proof.",
        "char_start": 0,
        "char_end": 15,
        "statement_char_start": 0,
        "statement_char_end": 8,
        "proof_char_start": 9,
        "proof_char_end": 15,
        "statement_kind": "theorem",
        "parser_version": "v0",
        "job_id": job_id,
    }
    assert units.add_proposed(**unit_args)
    assert not units.add_proposed(**unit_args)
    units.set_review(
        unit_args["unit_id"],
        status="validated",
        review_metadata={"reviewer": "owner"},
    )
    unit = units.get(unit_args["unit_id"])
    assert unit["status"] == "validated"
    assert json.loads(unit["metadata_json"])["reviewer"] == "owner"

    cards = TechniqueCardsRepo(db.connect())
    assert cards.add(
        card_id="tc-1234567890abcdef",
        proof_unit_id=unit_args["unit_id"],
        job_id=job_id,
        techniques=["induction"],
        summary="Use induction.",
        evidence_quotes=["Proof."],
        taxonomy_version="open-v0",
    )
    assert not cards.add(
        card_id="tc-1234567890abcdef",
        proof_unit_id=unit_args["unit_id"],
        job_id=job_id,
        techniques=["induction"],
        summary="Use induction.",
        evidence_quotes=["Proof."],
        taxonomy_version="open-v0",
    )
    card = cards.get_for_unit(unit_args["unit_id"], "open-v0")
    assert json.loads(card["techniques_json"]) == ["induction"]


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
