from __future__ import annotations

import json
from pathlib import Path

import pytest

from paper_rag.config import AppConfig
from paper_rag.core import ingest_pdf
from paper_rag.db import (
    Database,
    JobsRepo,
    ProofUnitsRepo,
    ProviderCallsRepo,
    SourceDocumentsRepo,
    ensure_bootstrap,
)
from paper_rag.policy import PolicyEngine
from paper_rag.providers import GenerationRequest, GenerationResult, ProviderRegistry
from paper_rag.providers.retry import RetryPolicy
from paper_rag.segmentation import SEGMENT_PROMPT_VERSION, SegmentDeps, run_segmentation

FIXTURES = Path(__file__).parent / "fixtures"
PDFS = ("category-theory.pdf", "topology.pdf", "computability.pdf")


class DynamicSegmentationProvider:
    def __init__(self) -> None:
        self.calls = 0
        self.paper_attempts: list[str] = []
        self.interrupt_on_call: int | None = None

    def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
        self.calls += 1
        self.paper_attempts.append(str(request.metadata["paper_id"]))
        if self.calls == self.interrupt_on_call:
            raise KeyboardInterrupt("synthetic batch interruption")
        text = request.messages[0].content.removeprefix("Document:\n")
        statement_end = min(40, len(text) - 2)
        proof_start = statement_end + 1
        output = json.dumps(
            {
                "proposals": [
                    {
                        "statement_span": [0, statement_end],
                        "proof_span": [proof_start, len(text)],
                        "statement_kind": "other",
                    }
                ]
            }
        )
        return GenerationResult(
            text=output,
            model_id=model_id,
            requested_model_id=model_id,
            provider="fake",
            input_tokens=120,
            output_tokens=25,
            stop_reason="stop",
            latency_ms=1,
            record_id=0,
        )


def make_batch_env(tmp_path: Path, *, budget: float = 3.0, priced: bool = False):  # type: ignore[no-untyped-def]
    pricing = "pricing: {input_usd_per_mtok: 1000.0, output_usd_per_mtok: 1000.0}" if priced else ""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"""
providers:
  fake: {{type: openai-compatible, base_url: http://example.invalid, requires_api_key: false}}
models:
  fake/model:
    provider: fake
    structured_output: true
    retention_class: local-only
    {pricing}
tasks:
  segmentation:
    models: [fake/model]
    require_structured_output: true
    max_cost_per_job_usd: {budget}
    on_exhaustion: pause
"""
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "batch.sqlite3")
    database.migrate()
    ids = ensure_bootstrap(database.connect(), config)
    documents = SourceDocumentsRepo(database.connect())
    paper_ids: list[str] = []
    for filename in PDFS:
        paper = ingest_pdf(FIXTURES / filename)
        paper_ids.append(paper.id)
        documents.upsert(
            collection_id=ids["default_collection_id"],
            external_id=paper.id,
            title=paper.title,
            content_hash=paper.content_hash,
            metadata={"source_path": str(paper.source_path)},
        )
    provider = DynamicSegmentationProvider()

    def deps(prompt_version: str = SEGMENT_PROMPT_VERSION) -> SegmentDeps:
        jobs = JobsRepo(database.connect())
        registry = ProviderRegistry(
            config,
            jobs,
            ProviderCallsRepo(database.connect()),
            {"fake": provider},
            project_id=ids["project_id"],
            prompt_version=prompt_version,
            retry=RetryPolicy(max_attempts=1),
        )
        return SegmentDeps(
            config=config,
            engine=PolicyEngine(config),
            providers=registry,
            documents=documents,
            jobs=jobs,
            proof_units=ProofUnitsRepo(database.connect()),
            prompt_version=prompt_version,
        )

    return database, paper_ids, provider, deps


def test_batch_is_idempotent_for_unchanged_inputs(tmp_path: Path) -> None:
    database, paper_ids, provider, deps = make_batch_env(tmp_path)
    first = run_segmentation(None, deps=deps())
    assert first.status == "ok" and first.succeeded == 3
    assert provider.calls == 3
    assert ProofUnitsRepo(database.connect()).count_by_status("proposed") == 3

    second = run_segmentation(paper_ids, deps=deps())
    assert second.status == "ok" and second.skipped == 3
    assert provider.calls == 3


def test_no_full_corpus_reprocessing_after_interrupted_batch(tmp_path: Path) -> None:
    _, paper_ids, provider, deps = make_batch_env(tmp_path)
    provider.interrupt_on_call = 2
    with pytest.raises(KeyboardInterrupt, match="synthetic batch interruption"):
        run_segmentation(paper_ids, deps=deps())

    provider.interrupt_on_call = None
    resumed = run_segmentation(paper_ids, deps=deps())
    assert resumed.status == "ok"
    assert resumed.skipped == 1 and resumed.succeeded == 2
    assert provider.paper_attempts.count(paper_ids[0]) == 1
    assert provider.calls == 4


def test_changed_prompt_version_rekeys_segmentation_job(tmp_path: Path) -> None:
    database, paper_ids, provider, deps = make_batch_env(tmp_path)
    first = run_segmentation([paper_ids[0]], deps=deps("seg_v1"))
    changed = run_segmentation([paper_ids[0]], deps=deps("seg_v2"))
    repeated = run_segmentation([paper_ids[0]], deps=deps("seg_v2"))
    assert first.succeeded == changed.succeeded == 1
    assert repeated.skipped == 1
    assert provider.calls == 2
    jobs = JobsRepo(database.connect()).list_for_task("segmentation")
    assert {row["prompt_version"] for row in jobs} == {"seg_v1", "seg_v2"}
    assert len(changed.reports[0].proof_unit_ids) == 1


def test_segmentation_budget_exhaustion_pauses_batch_before_provider_call(tmp_path: Path) -> None:
    database, _, provider, deps = make_batch_env(tmp_path, budget=0.000001, priced=True)
    report = run_segmentation(None, deps=deps())
    assert report.status == "paused" and report.paused == 1
    assert len(report.reports) == 1
    assert provider.calls == 0
    jobs = JobsRepo(database.connect()).list_for_task("segmentation")
    assert len(jobs) == 1 and jobs[0]["status"] == "paused"
