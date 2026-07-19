from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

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
from paper_rag.segmentation import (
    SEGMENT_PROMPT_VERSION,
    SegmentationProposal,
    SegmentDeps,
    proof_unit_id,
    segment_paper,
)

FIXTURES = Path(__file__).parent / "fixtures"


class SegmentProvider:
    def __init__(self, output: str) -> None:
        self.output = output
        self.calls = 0

    def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
        self.calls += 1
        return GenerationResult(
            text=self.output,
            model_id=model_id,
            requested_model_id=model_id,
            provider="fake",
            input_tokens=100,
            output_tokens=30,
            stop_reason="stop",
            latency_ms=2,
            record_id=0,
        )


def segmentation_env(tmp_path: Path, output: str):  # type: ignore[no-untyped-def]
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
providers:
  fake: {type: openai-compatible, base_url: http://example.invalid, requires_api_key: false}
models:
  fake/model: {provider: fake, structured_output: true, retention_class: local-only}
tasks:
  segmentation:
    models: [fake/model]
    require_structured_output: true
    max_cost_per_job_usd: 3.0
    on_exhaustion: pause
"""
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "paper-rag.sqlite3")
    database.migrate()
    ids = ensure_bootstrap(database.connect(), config)
    paper = ingest_pdf(FIXTURES / "category-theory.pdf")
    documents = SourceDocumentsRepo(database.connect())
    documents.upsert(
        collection_id=ids["default_collection_id"],
        external_id=paper.id,
        title=paper.title,
        content_hash=paper.content_hash,
        metadata={"source_path": str(paper.source_path)},
    )
    provider = SegmentProvider(output)
    jobs = JobsRepo(database.connect())
    units = ProofUnitsRepo(database.connect())
    registry = ProviderRegistry(
        config,
        jobs,
        ProviderCallsRepo(database.connect()),
        {"fake": provider},
        project_id=ids["project_id"],
        prompt_version=SEGMENT_PROMPT_VERSION,
        retry=RetryPolicy(max_attempts=1),
    )
    deps = SegmentDeps(
        config=config,
        engine=PolicyEngine(config),
        providers=registry,
        documents=documents,
        jobs=jobs,
        proof_units=units,
    )
    return paper, provider, jobs, units, deps


def proposal_output(text: str) -> str:
    statement_start = text.index("Theorem 4.2")
    statement_end = statement_start + len("Theorem 4.2")
    proof_start = text.index("its proof", statement_end)
    return json.dumps(
        {
            "proposals": [
                {
                    "statement_span": [statement_start, statement_end],
                    "proof_span": [proof_start, len(text)],
                    "statement_kind": "theorem",
                }
            ]
        }
    )


def test_proposal_validation_rejects_overlapping_spans() -> None:
    with pytest.raises(ValidationError, match="must end before"):
        SegmentationProposal(
            statement_span=(0, 10),
            proof_span=(9, 20),
            statement_kind="lemma",
        )


def test_segment_paper_persists_stable_proof_unit_and_provenance(tmp_path: Path) -> None:
    paper = ingest_pdf(FIXTURES / "category-theory.pdf")
    paper, provider, jobs, units, deps = segmentation_env(tmp_path, proposal_output(paper.text))
    report = segment_paper(paper.id, deps=deps)
    assert report.status == "succeeded" and report.proposed == 1
    assert provider.calls == 1
    row = units.get(report.proof_unit_ids[0])
    assert row["status"] == "proposed"
    assert row["job_id"] == report.job_id
    assert row["statement_text"] == "Theorem 4.2"
    assert report.proof_unit_ids[0] == proof_unit_id(
        paper.id,
        row["char_start"],
        row["char_end"],
        row["parser_version"],
    )
    assert jobs.get(report.job_id)["status"] == "succeeded"

    resumed = segment_paper(paper.id, deps=deps)
    assert resumed.status == "skipped"
    assert resumed.proof_unit_ids == report.proof_unit_ids
    assert provider.calls == 1


def test_segment_paper_accepts_fenced_json_and_persists_unit(tmp_path: Path) -> None:
    paper = ingest_pdf(FIXTURES / "category-theory.pdf")
    output = f"```json\n{proposal_output(paper.text)}\n```"
    paper, provider, jobs, units, deps = segmentation_env(tmp_path, output)

    report = segment_paper(paper.id, deps=deps)

    assert report.status == "succeeded"
    assert report.proposed == 1
    assert provider.calls == 1
    row = units.get(report.proof_unit_ids[0])
    assert row is not None
    assert row["statement_text"] == "Theorem 4.2"
    assert row["job_id"] == report.job_id
    assert jobs.get(report.job_id)["status"] == "succeeded"


def test_malformed_segmentation_fails_job_without_units(tmp_path: Path) -> None:
    paper, provider, jobs, units, deps = segmentation_env(tmp_path, "{not-json")
    report = segment_paper(paper.id, deps=deps)
    assert report.status == "failed"
    assert "MalformedResponseError" in report.error
    assert provider.calls == 1
    assert units.list_for_paper(paper.id) == []
    job = jobs.get(report.job_id)
    assert job["status"] == "failed"
    assert job["error_code"] == "MalformedResponseError"


def test_fenced_malformed_segmentation_fails_job_without_units(tmp_path: Path) -> None:
    paper, provider, jobs, units, deps = segmentation_env(
        tmp_path,
        "```json\n{not-json\n```",
    )

    report = segment_paper(paper.id, deps=deps)

    assert report.status == "failed"
    assert "MalformedResponseError" in report.error
    assert provider.calls == 1
    assert units.list_for_paper(paper.id) == []
    job = jobs.get(report.job_id)
    assert job["status"] == "failed"
    assert job["error_code"] == "MalformedResponseError"
