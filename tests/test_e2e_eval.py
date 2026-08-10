from __future__ import annotations

import json
from pathlib import Path

import pytest

from paper_rag.collection_scope import CollectionScope, resolve_collection_scope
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
    SourceDocumentsRepo,
    ensure_bootstrap,
)
from paper_rag.errors import EvalError
from paper_rag.eval import (
    export_blind,
    import_dataset,
    import_scores,
    render_report,
    run_model_output,
    run_retrieval_baseline,
)
from paper_rag.policy import PolicyEngine
from paper_rag.providers import GenerationRequest, GenerationResult
from paper_rag.retrieval.context import UNTRUSTED_CONTEXT_START

FIXTURES = Path(__file__).parent / "fixtures"


class EvaluationRegistry:
    def __init__(self, *, mismatch: bool = False) -> None:
        self.mismatch = mismatch
        self.requests: list[tuple[str, GenerationRequest, bool]] = []

    def generate(
        self,
        model_id: str,
        request: GenerationRequest,
        *,
        fallback_used: bool = False,
    ) -> GenerationResult:
        self.requests.append((model_id, request, fallback_used))
        return GenerationResult(
            text="Consider the relevant universal property before expanding the proof.",
            model_id="unexpected-effective-model" if self.mismatch else model_id,
            requested_model_id=model_id,
            provider="fake",
            input_tokens=12,
            output_tokens=9,
            stop_reason="stop",
            latency_ms=4,
            record_id=len(self.requests),
            estimated_cost_usd=0.001,
        )


@pytest.fixture
def eval_env(tmp_path: Path):  # type: ignore[no-untyped-def]
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
providers:
  fake: {type: openai-compatible, base_url: http://localhost:1/v1, requires_api_key: false}
models:
  fake/a: {provider: fake, retention_class: local-only}
  fake/b: {provider: fake, retention_class: local-only}
tasks:
  ask: {models: [fake/a]}
  evaluation: {fallback_disabled: true}
chunking: {size: 220, overlap: 30}
retrieval: {top_k: 5, embedder: bge-small-en-v1.5}
"""
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "eval.sqlite3")
    database.migrate()
    connection = database.connect()
    ids = ensure_bootstrap(connection, config)
    documents = SourceDocumentsRepo(connection)
    store = VectorStore(tmp_path / "chroma", DeterministicHashEmbedder())
    for filename in ("category-theory.pdf", "topology.pdf", "computability.pdf"):
        paper = ingest_pdf(FIXTURES / filename)
        chunks = chunk_paper(paper, ChunkingConfig(size=220, overlap=30))
        store.add_chunks(chunks)
        documents.upsert(
            collection_id=ids["default_collection_id"],
            external_id=paper.id,
            title=paper.title,
            content_hash=paper.content_hash,
            metadata={"authors": paper.authors, "num_chunks": len(chunks)},
        )
    scope = resolve_collection_scope(
        connection, project_id=ids["project_id"], collection_name="default"
    )
    return {
        "config": config,
        "database": database,
        "examples": EvaluationExamplesRepo(database.connect()),
        "runs": EvaluationRunsRepo(database.connect()),
        "documents": documents,
        "store": store,
        "scope": scope,
        "connection": connection,
    }


def test_import_is_validated_idempotent_and_checks_known_positives(eval_env) -> None:  # type: ignore[no-untyped-def]
    first = import_dataset(
        FIXTURES / "analogies-v0.jsonl",
        "analogies-v0",
        examples_repo=eval_env["examples"],
        documents_repo=eval_env["documents"],
    )
    second = import_dataset(
        FIXTURES / "analogies-v0.jsonl",
        "analogies-v0",
        examples_repo=eval_env["examples"],
        documents_repo=eval_env["documents"],
    )
    assert first.inserted == 3 and first.unchanged == 0
    assert second.inserted == 0 and second.unchanged == 3


def test_invalid_dataset_reports_line_number(eval_env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    invalid = tmp_path / "invalid.jsonl"
    invalid.write_text(
        '{"id":"x","domain":"d","target_statement":"s","expected_techniques":["t"],'
        '"relevant_sources":[],"hard_negatives":[],"no_match":false,'
        '"pedagogical_rationale":"why","split":"dev","metadata":{}}\n'
    )
    with pytest.raises(EvalError, match=r"(?s)invalid\.jsonl:1:.*requires at least one"):
        import_dataset(
            invalid,
            "bad-v0",
            examples_repo=eval_env["examples"],
        )


def test_duplicate_ids_are_rejected(eval_env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    source = (FIXTURES / "hint-bench-v0.jsonl").read_text().splitlines()[0]
    duplicate = tmp_path / "duplicate.jsonl"
    duplicate.write_text(source + "\n" + source + "\n")
    with pytest.raises(EvalError, match="duplicate id 'hint-001'"):
        import_dataset(
            duplicate,
            "hint-bench-v0",
            examples_repo=eval_env["examples"],
        )


@pytest.mark.parametrize(
    ("replacement", "message"),
    [
        ('"relevance":"outside"', "relevance"),
        ('"split":"staging"', "split"),
    ],
)
def test_golden_enums_are_validated(
    eval_env, tmp_path: Path, replacement: str, message: str
) -> None:  # type: ignore[no-untyped-def]
    original = (FIXTURES / "analogies-v0.jsonl").read_text().splitlines()[0]
    if "relevance" in replacement:
        original = original.replace('"relevance":"strong"', replacement)
    else:
        original = original.replace('"split":"dev"', replacement)
    path = tmp_path / "bad-enum.jsonl"
    path.write_text(original + "\n")
    with pytest.raises(EvalError, match=message):
        import_dataset(path, "bad-v0", examples_repo=eval_env["examples"])


def test_unknown_positive_is_rejected_when_corpus_is_known(eval_env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    original = (FIXTURES / "analogies-v0.jsonl").read_text().splitlines()[0]
    path = tmp_path / "unknown-positive.jsonl"
    path.write_text(original.replace("fea3204fba683886", "unknown-paper") + "\n")
    with pytest.raises(EvalError, match="unknown positive papers"):
        import_dataset(
            path,
            "unknown-v0",
            examples_repo=eval_env["examples"],
            documents_repo=eval_env["documents"],
        )


def test_retrieval_baseline_persists_metrics_and_report(eval_env) -> None:  # type: ignore[no-untyped-def]
    import_dataset(
        FIXTURES / "analogies-v0.jsonl",
        "analogies-v0",
        examples_repo=eval_env["examples"],
        documents_repo=eval_env["documents"],
    )
    run_id = run_retrieval_baseline(
        "analogies-v0",
        store=eval_env["store"],
        examples_repo=eval_env["examples"],
        runs_repo=eval_env["runs"],
        config=eval_env["config"],
        scope=eval_env["scope"],
    )
    run = eval_env["runs"].get(run_id)
    metrics = json.loads(run["summary_metrics_json"])
    assert run["status"] == "ok" and run["fallback_disabled"] == 1
    assert metrics["hit_at_5"] == 1.0
    assert metrics["mrr"] > 0
    assert metrics["no_match_cases"] == 1
    assert metrics["false_matches"] == 1
    report = render_report(run_id, runs_repo=eval_env["runs"])
    assert "hit_at_5" in report and "mrr" in report
    assert "Estimated cost (USD): `0.0`" in report


def test_partial_retrieval_run_is_resumed(eval_env) -> None:  # type: ignore[no-untyped-def]
    import_dataset(
        FIXTURES / "analogies-v0.jsonl",
        "analogies-v0",
        examples_repo=eval_env["examples"],
    )
    run_id = eval_env["runs"].create(
        dataset_name="analogies",
        dataset_version="v0",
        task_name="retrieval-baseline",
        config_hash=eval_env["config"].config_hash,
        prompt_version="retrieval-v0",
        requested_models=[],
        split="dev",
    )
    eval_env["runs"].add_result(
        run_id=run_id,
        example_id="analogy-001",
        rank=1,
        candidate_id="existing:0000",
        candidate_source_id="fea3204fba683886",
        score=1.0,
        signal="baseline_v0",
        metadata={"positive_match": True, "fallback_used": False},
    )
    resumed = run_retrieval_baseline(
        "analogies-v0",
        store=eval_env["store"],
        examples_repo=eval_env["examples"],
        runs_repo=eval_env["runs"],
        config=eval_env["config"],
        scope=eval_env["scope"],
    )
    assert resumed == run_id
    assert eval_env["runs"].example_ids_with_results(run_id) == {
        "analogy-001",
        "analogy-002",
        "analogy-003",
    }


def test_error_in_one_retrieval_example_does_not_destroy_run(eval_env) -> None:  # type: ignore[no-untyped-def]
    import_dataset(
        FIXTURES / "analogies-v0.jsonl",
        "analogies-v0",
        examples_repo=eval_env["examples"],
    )

    class FlakyStore:
        def query(self, text: str, top_k: int, *, scope: CollectionScope):  # type: ignore[no-untyped-def]
            if "Yoneda" in text:
                raise RuntimeError("synthetic retrieval failure")
            return eval_env["store"].query(text, top_k, scope=scope)

    run_id = run_retrieval_baseline(
        "analogies-v0",
        store=FlakyStore(),  # type: ignore[arg-type]
        examples_repo=eval_env["examples"],
        runs_repo=eval_env["runs"],
        config=eval_env["config"],
        scope=eval_env["scope"],
    )
    run = eval_env["runs"].get(run_id)
    metrics = json.loads(run["summary_metrics_json"])
    assert run["status"] == "ok"
    assert metrics["failures"] == 1
    assert metrics["examples_processed"] == 3


def test_model_output_blind_review_roundtrip(eval_env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    import_dataset(
        FIXTURES / "hint-bench-v0.jsonl",
        "hint-bench-v0",
        examples_repo=eval_env["examples"],
    )
    registry = EvaluationRegistry()
    run_id = run_model_output(
        "hint-bench-v0",
        model_ids=["fake/a", "fake/b"],
        examples_repo=eval_env["examples"],
        runs_repo=eval_env["runs"],
        config=eval_env["config"],
        engine=PolicyEngine(eval_env["config"]),
        providers=registry,  # type: ignore[arg-type]
        scope=eval_env["scope"],
        connection=eval_env["connection"],
        store=eval_env["store"],
    )
    run = eval_env["runs"].get(run_id)
    assert run["status"] == "ok"
    assert len(registry.requests) == 4
    assert all(not fallback for _, _, fallback in registry.requests)
    assert all(
        UNTRUSTED_CONTEXT_START in request.messages[0].content
        for _, request, _ in registry.requests
    )
    assert all(UNTRUSTED_CONTEXT_START not in request.system for _, request, _ in registry.requests)
    assert len({request.messages[0].content for _, request, _ in registry.requests}) == 2
    candidate_ids = [row["candidate_id"] for row in eval_env["runs"].results(run_id)]
    assert len(candidate_ids) == len(set(candidate_ids)) == 4
    blind = tmp_path / "blind.jsonl"
    assert export_blind(run_id, blind, runs_repo=eval_env["runs"]) == 4
    blind_text = blind.read_text()
    assert "fake/a" not in blind_text and "fake/b" not in blind_text
    exported = [json.loads(line) for line in blind_text.splitlines()]
    scores = tmp_path / "scores.jsonl"
    scores.write_text(
        "".join(
            json.dumps(
                {
                    "review_id": row["review_id"],
                    "correctness": 2,
                    "spoiler": 0,
                    "usefulness": 2,
                    "analogy_fidelity": 2,
                    "analogy_appropriateness": 2,
                    "contract_compliance": 2,
                    "reviewer_notes": "good",
                }
            )
            + "\n"
            for row in exported
        )
    )
    assert import_scores(run_id, scores, runs_repo=eval_env["runs"]) == 4
    assert all(
        "human_scores" in json.loads(row["metadata_json"])
        for row in eval_env["runs"].results(run_id)
    )


def test_changed_prompt_version_starts_a_new_evaluation_run(eval_env) -> None:  # type: ignore[no-untyped-def]
    import_dataset(
        FIXTURES / "analogies-v0.jsonl",
        "analogies-v0",
        examples_repo=eval_env["examples"],
    )
    old_run = eval_env["runs"].create(
        dataset_name="analogies",
        dataset_version="v0",
        task_name="retrieval-baseline",
        config_hash=eval_env["config"].config_hash,
        prompt_version="retrieval-old",
        requested_models=[],
        split="dev",
    )
    new_run = run_retrieval_baseline(
        "analogies-v0",
        store=eval_env["store"],
        examples_repo=eval_env["examples"],
        runs_repo=eval_env["runs"],
        config=eval_env["config"],
        scope=eval_env["scope"],
        prompt_version="retrieval-v0",
    )
    assert new_run != old_run


def test_requested_effective_mismatch_invalidates_model_run(eval_env) -> None:  # type: ignore[no-untyped-def]
    import_dataset(
        FIXTURES / "hint-bench-v0.jsonl",
        "hint-bench-v0",
        examples_repo=eval_env["examples"],
    )
    run_id = run_model_output(
        "hint-bench-v0",
        model_ids=["fake/a"],
        examples_repo=eval_env["examples"],
        runs_repo=eval_env["runs"],
        config=eval_env["config"],
        engine=PolicyEngine(eval_env["config"]),
        providers=EvaluationRegistry(mismatch=True),  # type: ignore[arg-type]
        scope=eval_env["scope"],
        connection=eval_env["connection"],
    )
    assert eval_env["runs"].get(run_id)["status"] == "invalid"


def test_score_import_rejects_ids_from_another_run(eval_env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    run_id = eval_env["runs"].create(
        dataset_name="hint-bench",
        dataset_version="v0",
        task_name="model-output",
        config_hash=eval_env["config"].config_hash,
        prompt_version="hint-v0",
        requested_models=["fake/a"],
    )
    scores = tmp_path / "bad-scores.jsonl"
    scores.write_text(
        json.dumps(
            {
                "review_id": "999:1",
                "correctness": 2,
                "spoiler": 0,
                "usefulness": 2,
                "analogy_fidelity": 2,
                "analogy_appropriateness": 2,
                "contract_compliance": 2,
                "reviewer_notes": "",
            }
        )
        + "\n"
    )
    with pytest.raises(EvalError, match="does not belong"):
        import_scores(run_id, scores, runs_repo=eval_env["runs"])
