from __future__ import annotations

import json
from pathlib import Path

from paper_rag.collection_scope import resolve_collection_scope
from paper_rag.config import AppConfig, ChunkingConfig
from paper_rag.core import (
    DeterministicHashEmbedder,
    VectorStore,
    chunk_paper,
    ingest_pdf,
)
from paper_rag.db import (
    Database,
    EvaluationExamplesRepo,
    EvaluationRunsRepo,
    JobsRepo,
    ProofUnitsRepo,
    SourceDocumentsRepo,
    ensure_bootstrap,
)
from paper_rag.eval import (
    MigrationDeps,
    import_dataset,
    migrate_golden_to_proof_ids,
    run_retrieval_baseline,
)
from paper_rag.segmentation import proof_unit_id

FIXTURES = Path(__file__).parent / "fixtures"


def golden_env(
    tmp_path: Path,
    *,
    include_topology: bool = True,
    parser_version: str = "v0",
):  # type: ignore[no-untyped-def]
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
providers:
  fake: {type: openai-compatible, base_url: http://example.invalid, requires_api_key: false}
models:
  fake/model: {provider: fake, retention_class: local-only}
tasks:
  evaluation: {fallback_disabled: true}
chunking: {size: 220, overlap: 30}
retrieval: {top_k: 5, embedder: test-hash}
"""
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "golden.sqlite3")
    database.migrate()
    ids = ensure_bootstrap(database.connect(), config)
    documents = SourceDocumentsRepo(database.connect())
    store = VectorStore(tmp_path / "chroma", DeterministicHashEmbedder())
    papers = {}
    for filename in ("category-theory.pdf", "topology.pdf", "computability.pdf"):
        paper = ingest_pdf(FIXTURES / filename)
        papers[filename] = paper
        chunks = chunk_paper(paper, ChunkingConfig(size=220, overlap=30))
        store.add_chunks(chunks)
        documents.upsert(
            collection_id=ids["default_collection_id"],
            external_id=paper.id,
            title=paper.title,
            content_hash=paper.content_hash,
            metadata={"source_path": str(paper.source_path)},
        )
    jobs = JobsRepo(database.connect())
    job_id, _ = jobs.get_or_create(
        project_id=ids["project_id"],
        task_name="segmentation",
        idempotency_key=f"golden-units-{parser_version}-{include_topology}",
        requested_model_id="fake/model",
        prompt_version="seg_v1",
        config_hash=config.config_hash,
        input_content_hash="fixture-corpus",
    )
    units = ProofUnitsRepo(database.connect())
    selected = ["category-theory.pdf"]
    if include_topology:
        selected.append("topology.pdf")
    unit_ids: dict[str, str] = {}
    for filename in selected:
        paper = papers[filename]
        document = documents.get_by_external_id(paper.id)
        unit_id = proof_unit_id(paper.id, 0, len(paper.text), parser_version)
        unit_ids[filename] = unit_id
        units.add_proposed(
            unit_id=unit_id,
            source_document_id=str(document["id"]),
            paper_id=paper.id,
            statement_text=paper.text[:1],
            proof_text=paper.text[1:],
            char_start=0,
            char_end=len(paper.text),
            statement_char_start=0,
            statement_char_end=1,
            proof_char_start=1,
            proof_char_end=len(paper.text),
            statement_kind="other",
            parser_version=parser_version,
            job_id=job_id,
        )
        units.set_review(
            unit_id,
            status="validated",
            review_metadata={"reviewer": "owner"},
        )
    scope = resolve_collection_scope(
        database.connect(), project_id=ids["project_id"], collection_name="default"
    )
    return config, database, documents, units, store, unit_ids, scope


def test_golden_v0_to_v1_migration_import_and_hit_rule(tmp_path: Path) -> None:
    config, database, documents, units, store, _, scope = golden_env(tmp_path)
    out = tmp_path / "analogies-v1.jsonl"
    report = migrate_golden_to_proof_ids(
        FIXTURES / "analogies-v0.jsonl",
        out,
        deps=MigrationDeps(proof_units=units),
    )
    assert report.mapped == 2
    assert report.needs_annotation == 0
    assert report.skipped_no_match_cases == 1  # ADR-023: carried, not dropped
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert len(rows) == 3
    assert all(row["schema_version"] == "v1" for row in rows)
    positives = [row for row in rows if not row["no_match"]]
    assert all("proof_id" in row["relevant_sources"][0] for row in positives)
    carried = [row for row in rows if row["no_match"]]
    assert len(carried) == 1
    assert carried[0]["id"] == "analogy-003"
    assert carried[0]["relevant_sources"] == []
    assert carried[0]["metadata"]["migrated_from"] == "analogies-v0"
    assert (tmp_path / "needs-annotation.jsonl").read_text() == ""

    # Re-migrating the same v0 file is idempotent: identical report and bytes.
    out_again = tmp_path / "analogies-v1-again.jsonl"
    report_again = migrate_golden_to_proof_ids(
        FIXTURES / "analogies-v0.jsonl",
        out_again,
        deps=MigrationDeps(proof_units=units),
    )
    assert report_again == report
    assert out_again.read_text() == out.read_text()

    examples = EvaluationExamplesRepo(database.connect())
    imported_v1 = import_dataset(
        out,
        "analogies-v1",
        examples_repo=examples,
        documents_repo=documents,
        proof_units_repo=units,
    )
    assert imported_v1.inserted == 3
    imported_v0 = import_dataset(
        FIXTURES / "analogies-v0.jsonl",
        "analogies-v0",
        examples_repo=examples,
        documents_repo=documents,
    )
    assert imported_v0.inserted == 3

    runs = EvaluationRunsRepo(database.connect())
    run_id = run_retrieval_baseline(
        "analogies-v1",
        store=store,
        examples_repo=examples,
        runs_repo=runs,
        config=config,
        proof_units_repo=units,
        scope=scope,
    )
    run = runs.get(run_id)
    metrics = json.loads(run["summary_metrics_json"])
    assert metrics["hit_at_5"] == 1.0
    assert metrics["no_match_cases"] == 1
    assert {row["signal"] for row in runs.results(run_id)} == {"baseline_v1"}


def test_unmapped_positive_is_written_to_needs_annotation(tmp_path: Path) -> None:
    _, _, _, units, _, _, _ = golden_env(tmp_path, include_topology=False)
    out = tmp_path / "analogies-v1.jsonl"
    report = migrate_golden_to_proof_ids(
        FIXTURES / "analogies-v0.jsonl",
        out,
        deps=MigrationDeps(proof_units=units),
    )
    assert report.mapped == 1 and report.needs_annotation == 1
    assert report.skipped_no_match_cases == 1  # analogy-003 is carried, not dropped
    annotations = [
        json.loads(line) for line in (tmp_path / "needs-annotation.jsonl").read_text().splitlines()
    ]
    assert annotations[0]["example_id"] == "analogy-002"
    assert "no validated ProofUnit" in annotations[0]["reason"]


def test_v1_hit_requires_matching_parser_version(tmp_path: Path) -> None:
    config, database, documents, units, store, _, scope = golden_env(
        tmp_path,
        include_topology=False,
        parser_version="v999",
    )
    out = tmp_path / "analogies-v1.jsonl"
    migrate_golden_to_proof_ids(
        FIXTURES / "analogies-v0.jsonl",
        out,
        deps=MigrationDeps(proof_units=units),
    )
    examples = EvaluationExamplesRepo(database.connect())
    import_dataset(
        out,
        "analogies-v1",
        examples_repo=examples,
        documents_repo=documents,
        proof_units_repo=units,
    )
    runs = EvaluationRunsRepo(database.connect())
    run_id = run_retrieval_baseline(
        "analogies-v1",
        store=store,
        examples_repo=examples,
        runs_repo=runs,
        config=config,
        proof_units_repo=units,
        scope=scope,
    )
    metrics = json.loads(runs.get(run_id)["summary_metrics_json"])
    assert metrics["hit_at_5"] == 0.0
