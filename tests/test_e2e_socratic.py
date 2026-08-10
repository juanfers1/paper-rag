from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from paper_rag.collection_scope import CollectionScope, resolve_collection_scope
from paper_rag.config import PARSER_VERSION, AppConfig, canonical_json
from paper_rag.db import (
    Database,
    EvaluationExamplesRepo,
    EvaluationRunsRepo,
    JobsRepo,
    ProofUnitsRepo,
    ProviderCallsRepo,
    SourceDocumentsRepo,
    TechniqueCardsRepo,
    ensure_bootstrap,
)
from paper_rag.errors import ProviderError
from paper_rag.eval import (
    SocraticEvalDeps,
    export_blind,
    import_dataset,
    render_report,
    run_socratic_hints,
)
from paper_rag.policy import PolicyEngine
from paper_rag.providers import (
    GenerationRequest,
    GenerationResult,
    ProviderRegistry,
    RetryPolicy,
)
from paper_rag.retrieval import FusionDeps, SignalHit
from paper_rag.socratic import HINT_PROMPT_VERSION

FIXTURES = Path(__file__).parent / "fixtures"
UNIT_ID = "pu-socratic-eval-fixture"


class EvalSignal:
    def __init__(
        self,
        name: str,
        *,
        fail_on: str | None = None,
        empty: bool = False,
    ) -> None:
        self.name = name
        self.fail_on = fail_on
        self.empty = empty
        self.queries: list[str] = []

    def retrieve(self, query: str, top_k: int, *, scope: CollectionScope) -> list[SignalHit]:
        self.queries.append(query)
        if self.fail_on is not None and self.fail_on in query:
            raise RuntimeError(f"{self.name} retrieval failed")
        if self.empty:
            return []
        return [
            SignalHit(
                signal=self.name,  # type: ignore[arg-type]
                rank=1,
                score=1.0,
                paper_id="paper-1",
                proof_id=UNIT_ID,
                text="A finite reduction argument.",
                start_index=0,
                parser_version=PARSER_VERSION,
            )
        ][:top_k]


class EvalProvider:
    def __init__(
        self,
        *,
        mismatch: bool = False,
        fail_tuple: tuple[str, str, int] | None = None,
    ) -> None:
        self.mismatch = mismatch
        self.fail_tuple = fail_tuple
        self.requests: list[tuple[str, GenerationRequest]] = []

    def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
        self.requests.append((model_id, request))
        example_id = str(request.metadata["evaluation_example_id"])
        level = int(request.metadata["hint_level"])
        if self.fail_tuple == (example_id, model_id, level):
            raise ProviderError("synthetic generation failure")
        if level == 1:
            text = (
                "Use induction immediately."
                if model_id == "b"
                else "Which quantity becomes simpler after a finite reduction?"
            )
        else:
            text = f"Use induction and compare Finite Structures, statement {UNIT_ID}."
        return GenerationResult(
            text=text,
            model_id="unexpected-effective-model" if self.mismatch else model_id,
            requested_model_id=model_id,
            provider="fake",
            input_tokens=20,
            output_tokens=10,
            stop_reason="stop",
            latency_ms=2,
            record_id=0,
        )


def make_eval_env(
    tmp_path: Path,
    *,
    mismatch: bool = False,
    fail_tuple: tuple[str, str, int] | None = None,
    retrieval_fail_on: str | None = None,
    grounded: bool = True,
):  # type: ignore[no-untyped-def]
    tmp_path.mkdir(parents=True, exist_ok=True)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
providers:
  fake: {type: openai-compatible, base_url: http://example.invalid, requires_api_key: false}
models:
  fake/a:
    provider: fake
    retention_class: local-only
    pricing: {input_usd_per_mtok: 1.0, output_usd_per_mtok: 2.0}
  fake/b:
    provider: fake
    retention_class: local-only
    pricing: {input_usd_per_mtok: 1.0, output_usd_per_mtok: 2.0}
tasks:
  proof_guidance: {models: [fake/a]}
retrieval:
  top_k: 3
  mode: fusion
  fusion: {k: 60, signals: [statement, technique, lexical]}
  gate: {min_fused_score: 0.0, min_signals: 1, enabled: true}
""",
        encoding="utf-8",
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "socratic-eval.sqlite3")
    database.migrate()
    connection = database.connect()
    ids = ensure_bootstrap(connection, config)
    jobs = JobsRepo(connection)
    units = ProofUnitsRepo(connection)
    cards = TechniqueCardsRepo(connection)
    document_id = SourceDocumentsRepo(connection).upsert(
        collection_id=ids["default_collection_id"],
        external_id="paper-1",
        title="Finite Structures",
        content_hash="d" * 64,
    )
    segment_job, _ = jobs.get_or_create(
        project_id=ids["project_id"],
        task_name="segmentation",
        idempotency_key="segment:eval-fixture",
        requested_model_id="fake/a",
        prompt_version="seg_v1",
        config_hash=config.config_hash,
        input_content_hash="d" * 64,
    )
    units.add_proposed(
        unit_id=UNIT_ID,
        source_document_id=document_id,
        paper_id="paper-1",
        statement_text="Every finite object admits the desired reduction.",
        proof_text=(
            "Choose a minimal counterexample and reduce it to a smaller finite object "
            "before invoking the hypothesis on the remaining structure."
        ),
        char_start=0,
        char_end=170,
        statement_char_start=0,
        statement_char_end=50,
        proof_char_start=51,
        proof_char_end=170,
        statement_kind="theorem",
        parser_version=PARSER_VERSION,
        job_id=segment_job,
    )
    units.set_review(UNIT_ID, status="validated", review_metadata={"reviewer": "owner"})
    cards.add(
        card_id="tc-socratic-eval-fixture",
        proof_unit_id=UNIT_ID,
        job_id=segment_job,
        techniques=["induction"],
        summary="Reduce to a smaller finite object.",
        evidence_quotes=["minimal counterexample"],
        taxonomy_version="open-v0",
    )
    examples = EvaluationExamplesRepo(connection)
    import_dataset(
        FIXTURES / "hint-bench-v0.jsonl",
        "hint-bench-v0",
        examples_repo=examples,
    )
    signals = {
        name: EvalSignal(
            name,
            fail_on=retrieval_fail_on if name == "statement" else None,
            empty=not grounded,
        )
        for name in ("statement", "technique", "lexical")
    }
    provider = EvalProvider(mismatch=mismatch, fail_tuple=fail_tuple)
    registry = ProviderRegistry(
        config,
        jobs,
        ProviderCallsRepo(connection),
        {"fake": provider},
        project_id=ids["project_id"],
        retry=RetryPolicy(max_attempts=1),
        prompt_version=HINT_PROMPT_VERSION,
    )
    runs = EvaluationRunsRepo(connection)
    scope = resolve_collection_scope(
        connection, project_id=ids["project_id"], collection_name="default"
    )
    deps = SocraticEvalDeps(
        fusion=FusionDeps(config=config.retrieval, signals=signals, proof_units=units),
        examples_repo=examples,
        runs_repo=runs,
        config=config,
        engine=PolicyEngine(config),
        provider_factory=lambda: registry,
        proof_units=units,
        cards=cards,
        scope=scope,
        connection=connection,
    )
    return {
        "config": config,
        "deps": deps,
        "provider": provider,
        "runs": runs,
        "signals": signals,
    }


def test_socratic_eval_uses_shared_guard_and_model_blind_export(
    tmp_path: Path,
) -> None:
    env = make_eval_env(tmp_path)
    run_id = run_socratic_hints(
        "hint-bench-v0",
        ["fake/a", "fake/b"],
        deps=env["deps"],
        levels=[1, 2],
    )

    run = env["runs"].get(run_id)
    rows = env["runs"].results(run_id)
    summary = json.loads(run["summary_metrics_json"])
    assert run["status"] == "ok"
    assert len(rows) == len(env["provider"].requests) == 8
    assert all(len(signal.queries) == 2 for signal in env["signals"].values())
    assert summary["guard_violation_rates"]["fake/a"]["N1"] == {
        "checked": 2,
        "rate": 0.0,
        "violations": 0,
    }
    assert summary["guard_violation_rates"]["fake/b"]["N1"] == {
        "checked": 2,
        "rate": 1.0,
        "violations": 2,
    }
    metadata = [json.loads(row["metadata_json"]) for row in rows]
    assert all(item["guard_report"] is not None for item in metadata)
    assert {item["hint_level"] for item in metadata} == {1, 2}

    report = render_report(run_id, runs_repo=env["runs"])
    assert "fake/a" not in report and "fake/b" not in report
    assert "| model-2 | N1 | 2 | 2 | 100.0% |" in report
    blind = tmp_path / "blind.jsonl"
    assert export_blind(run_id, blind, runs_repo=env["runs"]) == 8
    blind_text = blind.read_text(encoding="utf-8")
    assert "fake/a" not in blind_text and "fake/b" not in blind_text
    exported = [json.loads(line) for line in blind_text.splitlines()]
    assert all("guard_report" in row and "hint_level" in row for row in exported)
    assert all("Score contract_compliance" in row["contract_instructions"] for row in exported)


def test_socratic_eval_resumes_each_model_level_tuple(tmp_path: Path) -> None:
    env = make_eval_env(tmp_path)
    run_id = env["runs"].create(
        dataset_name="hint-bench",
        dataset_version="v0",
        task_name="socratic-hints",
        config_hash=env["config"].config_hash,
        prompt_version=HINT_PROMPT_VERSION,
        requested_models=["fake/a", "fake/b"],
        notes=canonical_json({"levels_mode": "explicit", "levels": [1, 2]}),
        split="dev",
    )
    env["runs"].add_result(
        run_id=run_id,
        example_id="hint-001",
        rank=None,
        candidate_id="persisted-tuple",
        candidate_source_id=None,
        score=None,
        signal="model_output",
        metadata={
            "status": "ok",
            "output": "Which quantity should be tracked?",
            "requested_model_id": "fake/a",
            "effective_model_id": "fake/a",
            "hint_level": 1,
            "input_hash": "persisted-input",
            "context_ids": [UNIT_ID],
            "input_tokens": 1,
            "output_tokens": 1,
            "estimated_cost_usd": 0.0,
            "guard_report": {"passed": True, "violations": []},
            "fallback_used": False,
        },
    )

    resumed = run_socratic_hints(
        "hint-bench-v0",
        ["fake/a", "fake/b"],
        deps=env["deps"],
        levels=[1, 2],
    )
    assert resumed == run_id
    assert len(env["provider"].requests) == 7
    assert len(env["runs"].results(run_id)) == 8
    summary = json.loads(env["runs"].get(run_id)["summary_metrics_json"])
    assert summary["successful_outputs"] == 8


def test_socratic_eval_model_mismatch_invalidates_run(tmp_path: Path) -> None:
    env = make_eval_env(tmp_path, mismatch=True)
    run_id = run_socratic_hints(
        "hint-bench-v0",
        ["fake/a"],
        deps=env["deps"],
        levels=[1],
    )
    run = env["runs"].get(run_id)
    summary = json.loads(run["summary_metrics_json"])
    assert run["status"] == "invalid"
    assert summary["model_mismatches"] == 2
    assert "Requested and effective model sets differ" in render_report(
        run_id, runs_repo=env["runs"]
    )


def test_socratic_eval_isolates_retrieval_and_generation_failures(tmp_path: Path) -> None:
    generation_env = make_eval_env(
        tmp_path / "generation",
        fail_tuple=("hint-001", "b", 2),
    )
    generation_run = run_socratic_hints(
        "hint-bench-v0",
        ["fake/a", "fake/b"],
        deps=generation_env["deps"],
        levels=[1, 2],
    )
    generation_summary = json.loads(
        generation_env["runs"].get(generation_run)["summary_metrics_json"]
    )
    assert generation_env["runs"].get(generation_run)["status"] == "ok"
    assert generation_summary["failures"] == 1
    assert generation_summary["successful_outputs"] == 7
    assert len(generation_env["runs"].results(generation_run)) == 8

    retrieval_env = make_eval_env(tmp_path / "retrieval", retrieval_fail_on="Yoneda")
    retrieval_run = run_socratic_hints(
        "hint-bench-v0",
        ["fake/a"],
        deps=retrieval_env["deps"],
        levels=[1, 2],
    )
    retrieval_rows = retrieval_env["runs"].results(retrieval_run)
    by_example = {
        example_id: [
            json.loads(row["metadata_json"])
            for row in retrieval_rows
            if row["evaluation_example_id"] == example_id
        ]
        for example_id in ("hint-001", "hint-002")
    }
    assert {row["status"] for row in by_example["hint-001"]} == {"error"}
    assert {row["status"] for row in by_example["hint-002"]} <= {"ok", "invalid"}
    assert len(retrieval_env["provider"].requests) == 2


def test_socratic_eval_ungrounded_refusals_do_not_construct_provider(tmp_path: Path) -> None:
    env = make_eval_env(tmp_path, grounded=False)
    factory_calls = {"count": 0}

    def forbidden_factory() -> ProviderRegistry:
        factory_calls["count"] += 1
        raise AssertionError("provider registry must remain lazy for N2 refusals")

    deps = replace(env["deps"], provider_factory=forbidden_factory)
    run_id = run_socratic_hints(
        "hint-bench-v0",
        ["fake/a"],
        deps=deps,
        levels=[2],
    )
    rows = env["runs"].results(run_id)
    assert factory_calls["count"] == 0
    assert {json.loads(row["metadata_json"])["status"] for row in rows} == {"refused"}
    assert all(json.loads(row["metadata_json"])["provider_call_skipped"] for row in rows)


def test_socratic_eval_fully_filtered_context_refuses_without_provider(tmp_path: Path) -> None:
    env = make_eval_env(tmp_path)
    values = env["config"].model_dump(mode="python")
    values["retrieval"]["context_max_bytes"] = 1
    values["retrieval"]["context_max_tokens"] = 1
    config = AppConfig.model_validate(values)
    factory_calls = {"count": 0}

    def forbidden_factory() -> ProviderRegistry:
        factory_calls["count"] += 1
        raise AssertionError("fully filtered context must not construct a provider")

    deps = replace(
        env["deps"],
        config=config,
        engine=PolicyEngine(config),
        fusion=replace(env["deps"].fusion, config=config.retrieval),
        provider_factory=forbidden_factory,
    )
    run_id = run_socratic_hints(
        "hint-bench-v0",
        ["fake/a"],
        deps=deps,
        levels=[2],
    )

    metadata = [json.loads(row["metadata_json"]) for row in env["runs"].results(run_id)]
    assert factory_calls["count"] == 0
    assert {item["status"] for item in metadata} == {"refused"}
    assert all(item["context_ids"] == [] for item in metadata)
    assert all(item["provider_call_skipped"] for item in metadata)
