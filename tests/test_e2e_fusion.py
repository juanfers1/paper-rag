from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from paper_rag.collection_scope import CollectionScope, resolve_collection_scope
from paper_rag.config import PARSER_VERSION, AppConfig, ChunkingConfig, canonical_json, stable_hash
from paper_rag.core import DeterministicHashEmbedder, VectorStore, chunk_paper, ingest_pdf
from paper_rag.db import (
    Database,
    EvaluationExamplesRepo,
    EvaluationRunsRepo,
    JobsRepo,
    ProofUnitsRepo,
    RetrievalResultInput,
    SourceDocumentsRepo,
    TechniqueCardsRepo,
    ensure_bootstrap,
)
from paper_rag.eval import (
    FusionEvalDeps,
    import_dataset,
    render_comparison,
    render_report,
    run_retrieval_baseline,
    run_retrieval_fusion,
)
from paper_rag.eval.schemas import AnalogyExample
from paper_rag.retrieval import (
    STATEMENTS_COLLECTION,
    TECHNIQUE_CARDS_COLLECTION,
    ChunkFtsIndex,
    EmbeddingIndex,
    FusionDeps,
    LexicalSignal,
    SignalHit,
    StatementSignal,
    SyncDeps,
    TechniqueSignal,
    sync_statement_index,
    sync_technique_index,
)
from paper_rag.segmentation import proof_unit_id

FIXTURES = Path(__file__).parent / "fixtures"

TEST_SCOPE = CollectionScope(
    project_id="project-test",
    collection_id="collection-test",
    collection_name="default",
    allowed_models=None,
    allowed_retention_classes=None,
    allowed_paper_ids=frozenset({"paper-1"}),
)


def make_config(tmp_path: Path, *, top_k: int = 5) -> AppConfig:
    path = tmp_path / "config.yaml"
    path.write_text(
        f"""
providers:
  fake: {{type: openai-compatible, base_url: http://example.invalid, requires_api_key: false}}
models:
  fake/model: {{provider: fake, retention_class: local-only}}
tasks:
  evaluation: {{fallback_disabled: true}}
retrieval:
  top_k: {top_k}
  embedder: test-hash
  mode: fusion
  fusion:
    k: 60
    signals: [statement, technique, lexical]
  gate:
    min_fused_score: 0.0
    min_signals: 1
    enabled: true
""",
        encoding="utf-8",
    )
    return AppConfig.load(path, env={})


class StaticSignal:
    def __init__(self, name: str, *, fail_on: str | None = None) -> None:
        self.name = name
        self.fail_on = fail_on
        self.queries: list[str] = []

    def retrieve(self, query: str, top_k: int, *, scope: CollectionScope) -> list[SignalHit]:
        self.queries.append(query)
        if self.fail_on is not None and self.fail_on in query:
            raise RuntimeError(f"{self.name} exploded")
        return [
            SignalHit(
                signal=self.name,  # type: ignore[arg-type]
                rank=1,
                score=1.0,
                paper_id="paper-1",
                chunk_id=f"{self.name}:{stable_hash(query)[:8]}",
                text=query,
                start_index=100,
                parser_version=PARSER_VERSION,
            )
        ][:top_k]


def add_example(
    repo: EvaluationExamplesRepo,
    *,
    example_id: str,
    target: str,
    no_match: bool,
) -> None:
    value = AnalogyExample(
        id=example_id,
        domain="test",
        target_statement=target,
        expected_techniques=["test-technique"],
        relevant_sources=([] if no_match else [{"paper_id": "paper-1", "relevance": "strong"}]),
        no_match=no_match,
        pedagogical_rationale="Synthetic runner coverage.",
        split="dev",
    ).model_dump(mode="json")
    repo.upsert_idempotent(
        example_id=example_id,
        dataset_name="synthetic",
        dataset_version="v0",
        split="dev",
        example_type="analogy",
        payload_json=canonical_json(value),
        content_hash=stable_hash(value),
    )


def test_fusion_runner_isolates_errors_and_persists_explainable_rows(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    database = Database(tmp_path / "runner.sqlite3")
    database.migrate()
    examples = EvaluationExamplesRepo(database.connect())
    runs = EvaluationRunsRepo(database.connect())
    units = ProofUnitsRepo(database.connect())
    add_example(examples, example_id="good", target="useful target", no_match=False)
    add_example(examples, example_id="bad", target="explode target", no_match=True)
    statement = StaticSignal("statement", fail_on="explode")
    technique = StaticSignal("technique")
    lexical = StaticSignal("lexical")
    fusion = FusionDeps(
        config=config.retrieval,
        signals={"statement": statement, "technique": technique, "lexical": lexical},
        proof_units=units,
    )
    run_id = run_retrieval_fusion(
        "synthetic-v0",
        deps=FusionEvalDeps(
            fusion=fusion,
            examples_repo=examples,
            runs_repo=runs,
            config=config,
            scope=TEST_SCOPE,
        ),
    )

    rows = runs.results(run_id)
    assert {row["signal"] for row in rows if row["evaluation_example_id"] == "good"} == {
        "statement",
        "technique",
        "lexical",
        "rrf",
    }
    bad_rows = [row for row in rows if row["evaluation_example_id"] == "bad"]
    assert len(bad_rows) == 1
    assert json.loads(bad_rows[0]["metadata_json"])["error"] == "RuntimeError"
    rrf_metadata = [
        json.loads(row["metadata_json"])
        for row in rows
        if row["signal"] == "rrf" and row["evaluation_example_id"] == "good"
    ]
    assert all("gate" in metadata and "per_signal_rank" in metadata for metadata in rrf_metadata)
    summary = json.loads(runs.get(run_id)["summary_metrics_json"])
    assert summary["failures"] == 1
    assert summary["gate_config"] == config.retrieval.gate.model_dump(mode="json")
    assert summary["experimental_gate"] is True
    assert runs.get(run_id)["estimated_cost_usd"] == 0.0


def test_fusion_runner_resumes_completed_examples_without_retrieval(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    database = Database(tmp_path / "resume.sqlite3")
    database.migrate()
    examples = EvaluationExamplesRepo(database.connect())
    runs = EvaluationRunsRepo(database.connect())
    units = ProofUnitsRepo(database.connect())
    add_example(examples, example_id="already-done", target="first target", no_match=False)
    add_example(examples, example_id="remaining", target="second target", no_match=False)
    run_id = runs.create(
        dataset_name="synthetic",
        dataset_version="v0",
        task_name="retrieval-fusion",
        config_hash=config.config_hash,
        prompt_version="retrieval-fusion-v0",
        requested_models=[],
        split="dev",
    )
    runs.add_result(
        run_id=run_id,
        example_id="already-done",
        rank=1,
        candidate_id="persisted",
        candidate_source_id="paper-1",
        score=0.1,
        signal="rrf",
        metadata={
            "abstained": False,
            "gate": {"abstain": False},
            "no_match": False,
            "parser_version": PARSER_VERSION,
            "per_signal_rank": {"lexical": 1},
            "positive_match": True,
        },
    )
    signals = {name: StaticSignal(name) for name in ("statement", "technique", "lexical")}
    resumed = run_retrieval_fusion(
        "synthetic-v0",
        deps=FusionEvalDeps(
            fusion=FusionDeps(config=config.retrieval, signals=signals, proof_units=units),
            examples_repo=examples,
            runs_repo=runs,
            config=config,
            scope=TEST_SCOPE,
        ),
    )
    assert resumed == run_id
    assert all(signal.queries == ["second target"] for signal in signals.values())


def test_add_results_rolls_back_an_incomplete_example(tmp_path: Path) -> None:
    database = Database(tmp_path / "atomic.sqlite3")
    database.migrate()
    runs = EvaluationRunsRepo(database.connect())
    run_id = runs.create(
        dataset_name="synthetic",
        dataset_version="v0",
        task_name="retrieval-fusion",
        config_hash="config",
        prompt_version="fusion-v0",
        requested_models=[],
    )
    duplicate = RetrievalResultInput(
        example_id="example-1",
        rank=1,
        candidate_id="same",
        candidate_source_id="paper-1",
        score=0.1,
        signal="rrf",
        metadata={},
    )
    with pytest.raises(sqlite3.IntegrityError):
        runs.add_results(run_id=run_id, rows=[duplicate, duplicate])
    assert runs.results(run_id) == []


def real_fusion_environment(tmp_path: Path):  # type: ignore[no-untyped-def]
    config = make_config(tmp_path)
    database = Database(tmp_path / "e2e.sqlite3")
    database.migrate()
    conn = database.connect()
    ids = ensure_bootstrap(conn, config)
    documents = SourceDocumentsRepo(conn)
    jobs = JobsRepo(conn)
    units = ProofUnitsRepo(conn)
    cards = TechniqueCardsRepo(conn)
    embedder = DeterministicHashEmbedder()
    lexical_index = ChunkFtsIndex(conn)
    store = VectorStore(tmp_path / "chunks", embedder, fts=lexical_index)
    statement_index = EmbeddingIndex(tmp_path / "derived", embedder, STATEMENTS_COLLECTION)
    card_index = EmbeddingIndex(tmp_path / "derived", embedder, TECHNIQUE_CARDS_COLLECTION)
    specs = {
        "category-theory.pdf": ("Yoneda", ["yoneda_embedding", "universal_property"]),
        "topology.pdf": ("finite subcover", ["finite_subcover"]),
    }
    unit_ids: dict[str, str] = {}
    for name, (term, _) in specs.items():
        paper = ingest_pdf(FIXTURES / name)
        store.add_chunks(chunk_paper(paper, ChunkingConfig(size=220, overlap=30)))
        document_id = documents.upsert(
            collection_id=ids["default_collection_id"],
            external_id=paper.id,
            title=paper.title,
            content_hash=paper.content_hash,
        )
        job_id, _ = jobs.get_or_create(
            project_id=ids["project_id"],
            task_name="segmentation",
            idempotency_key=f"segment:{paper.id}",
            requested_model_id="fake/model",
            prompt_version="seg-v1",
            config_hash=config.config_hash,
            input_content_hash=paper.content_hash,
        )
        start = paper.text.find(term)
        assert start >= 0
        statement_end = min(start + 90, len(paper.text) - 80)
        proof_end = min(statement_end + 80, len(paper.text))
        unit_id = proof_unit_id(paper.id, start, proof_end, PARSER_VERSION)
        units.add_proposed(
            unit_id=unit_id,
            source_document_id=document_id,
            paper_id=paper.id,
            statement_text=paper.text[start:statement_end],
            proof_text=paper.text[statement_end:proof_end],
            char_start=start,
            char_end=proof_end,
            statement_char_start=start,
            statement_char_end=statement_end,
            proof_char_start=statement_end,
            proof_char_end=proof_end,
            statement_kind="other",
            parser_version=PARSER_VERSION,
            job_id=job_id,
        )
        units.set_review(unit_id, status="validated", review_metadata={"reviewer": "owner"})
        unit_ids[name] = unit_id
    card_job, _ = jobs.get_or_create(
        project_id=ids["project_id"],
        task_name="technique_cards",
        idempotency_key="cards:e2e",
        requested_model_id="fake/model",
        prompt_version="cards-v1",
        config_hash=config.config_hash,
        input_content_hash="e2e-cards",
    )
    for name, (_, techniques) in specs.items():
        cards.add(
            card_id=f"card:{unit_ids[name]}",
            proof_unit_id=unit_ids[name],
            job_id=card_job,
            techniques=techniques,
            summary=f"Technique summary for {name}",
            evidence_quotes=["fixture"],
            taxonomy_version="open-v0",
        )
    sync_deps = SyncDeps(
        conn=conn,
        store=store,
        proof_units=units,
        cards=cards,
        statements_index=statement_index,
        cards_index=card_index,
        source_documents=documents,
    )
    sync_statement_index(deps=sync_deps)
    sync_technique_index(deps=sync_deps)
    fusion = FusionDeps(
        config=config.retrieval,
        signals={
            "statement": StatementSignal(statement_index, units),
            "technique": TechniqueSignal(card_index, cards, units),
            "lexical": LexicalSignal(lexical_index),
        },
        proof_units=units,
    )
    scope = resolve_collection_scope(conn, project_id=ids["project_id"], collection_name="default")
    return config, database, store, units, fusion, unit_ids, scope


def test_e2e_baseline_and_fusion_runs_render_comparison(tmp_path: Path) -> None:
    config, database, store, units, fusion, unit_ids, scope = real_fusion_environment(tmp_path)
    dataset_path = tmp_path / "analogies-v1.jsonl"
    payloads = [
        {
            "schema_version": "v1",
            "id": "yoneda",
            "example_type": "analogy",
            "domain": "category-theory",
            "target_statement": "Yoneda lemma representable functor",
            "expected_techniques": ["yoneda_embedding"],
            "relevant_sources": [
                {"proof_id": unit_ids["category-theory.pdf"], "relevance": "strong"}
            ],
            "hard_negatives": [],
            "no_match": False,
            "pedagogical_rationale": "Fixture positive.",
            "split": "dev",
            "metadata": {},
        },
        {
            "schema_version": "v1",
            "id": "subcover",
            "example_type": "analogy",
            "domain": "topology",
            "target_statement": "finite subcover compact open cover",
            "expected_techniques": ["finite_subcover"],
            "relevant_sources": [{"proof_id": unit_ids["topology.pdf"], "relevance": "strong"}],
            "hard_negatives": [],
            "no_match": False,
            "pedagogical_rationale": "Fixture positive.",
            "split": "dev",
            "metadata": {},
        },
        {
            "schema_version": "v1",
            "id": "no-match",
            "example_type": "analogy",
            "domain": "other",
            "target_statement": "quantum banana orbital",
            "expected_techniques": ["none"],
            "relevant_sources": [],
            "hard_negatives": [],
            "no_match": True,
            "pedagogical_rationale": "Fixture abstention case.",
            "split": "dev",
            "metadata": {},
        },
    ]
    dataset_path.write_text(
        "".join(json.dumps(payload, sort_keys=True) + "\n" for payload in payloads),
        encoding="utf-8",
    )
    examples = EvaluationExamplesRepo(database.connect())
    runs = EvaluationRunsRepo(database.connect())
    import_dataset(
        dataset_path,
        "analogies-v1",
        examples_repo=examples,
        proof_units_repo=units,
    )
    baseline = run_retrieval_baseline(
        "analogies-v1",
        store=store,
        examples_repo=examples,
        runs_repo=runs,
        config=config,
        proof_units_repo=units,
        scope=scope,
    )
    fusion_run = run_retrieval_fusion(
        "analogies-v1",
        deps=FusionEvalDeps(
            fusion=fusion,
            examples_repo=examples,
            runs_repo=runs,
            config=config,
            scope=scope,
        ),
    )

    signals = {row["signal"] for row in runs.results(fusion_run)}
    assert signals == {"statement", "technique", "lexical", "rrf"}
    assert {
        row["evaluation_example_id"] for row in runs.results(fusion_run) if row["signal"] == "rrf"
    } == {"yoneda", "subcover", "no-match"}
    markdown = render_comparison([baseline, fusion_run], runs_repo=runs)
    assert "retrieval-baseline" in markdown
    assert "retrieval-fusion" in markdown
    assert "Per-signal contribution" in markdown
    assert "Gate settings" in markdown
    fusion_report = render_report(fusion_run, runs_repo=runs)
    assert "EXPERIMENTAL fusion evaluation report" in fusion_report
    assert "observe mode" in fusion_report
