from __future__ import annotations

import json
from pathlib import Path

import pytest

from paper_rag.cards import CARD_PROMPT_VERSION, CardDeps, extract_cards, technique_card_id
from paper_rag.config import AppConfig
from paper_rag.db import (
    Database,
    JobsRepo,
    ProofUnitsRepo,
    ProviderCallsRepo,
    SourceDocumentsRepo,
    TechniqueCardsRepo,
    ensure_bootstrap,
)
from paper_rag.errors import CardError
from paper_rag.policy import PolicyEngine
from paper_rag.providers import GenerationRequest, GenerationResult, ProviderRegistry
from paper_rag.providers.retry import RetryPolicy


class CardProvider:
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
            input_tokens=50,
            output_tokens=20,
            stop_reason="stop",
            latency_ms=1,
            record_id=0,
        )


def card_env(
    tmp_path: Path,
    *,
    output: str | None = None,
    budget: float = 3.0,
    priced: bool = False,
):  # type: ignore[no-untyped-def]
    pricing = "pricing: {input_usd_per_mtok: 1000.0, output_usd_per_mtok: 1000.0}" if priced else ""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"""
providers:
  fake: {{type: openai-compatible, base_url: http://example.invalid, requires_api_key: false}}
models:
  fake/model:
    provider: fake
    retention_class: local-only
    {pricing}
tasks:
  technique_cards:
    models: [fake/model]
    max_cost_per_job_usd: {budget}
    on_exhaustion: pause
"""
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "cards.sqlite3")
    database.migrate()
    ids = ensure_bootstrap(database.connect(), config)
    documents = SourceDocumentsRepo(database.connect())
    document_id = documents.upsert(
        collection_id=ids["default_collection_id"],
        external_id="paper-1",
        title="A proof",
        content_hash="c" * 64,
    )
    jobs = JobsRepo(database.connect())
    segmentation_job, _ = jobs.get_or_create(
        project_id=ids["project_id"],
        task_name="segmentation",
        idempotency_key="seg-card-fixture",
        requested_model_id="fake/model",
        prompt_version="seg_v1",
        config_hash=config.config_hash,
        input_content_hash="c" * 64,
    )
    units = ProofUnitsRepo(database.connect())
    for unit_id, offset in (("pu-valid", 0), ("pu-proposed", 30)):
        units.add_proposed(
            unit_id=unit_id,
            source_document_id=document_id,
            paper_id="paper-1",
            statement_text="Every natural number has a successor.",
            proof_text="Apply induction to the natural number.",
            char_start=offset,
            char_end=offset + 20,
            statement_char_start=offset,
            statement_char_end=offset + 8,
            proof_char_start=offset + 9,
            proof_char_end=offset + 20,
            statement_kind="theorem",
            parser_version="v0",
            job_id=segmentation_job,
        )
    units.set_review(
        "pu-valid",
        status="validated",
        review_metadata={"reviewer": "owner"},
    )
    payload = output or json.dumps(
        {
            "techniques": ["induction"],
            "summary": "Apply induction.",
            "evidence_quotes": ["Apply induction to the natural number."],
            "taxonomy_version": "open-v0",
        }
    )
    provider = CardProvider(payload)
    registry = ProviderRegistry(
        config,
        jobs,
        ProviderCallsRepo(database.connect()),
        {"fake": provider},
        project_id=ids["project_id"],
        prompt_version=CARD_PROMPT_VERSION,
        retry=RetryPolicy(max_attempts=1),
    )
    cards = TechniqueCardsRepo(database.connect())
    deps = CardDeps(
        config=config,
        engine=PolicyEngine(config),
        providers=registry,
        jobs=jobs,
        proof_units=units,
        cards=cards,
    )
    return database, provider, jobs, units, cards, deps


def test_extract_cards_only_for_validated_units_and_resume(tmp_path: Path) -> None:
    _, provider, jobs, _, cards, deps = card_env(tmp_path)
    first = extract_cards(None, deps=deps)
    assert first.status == "ok" and first.succeeded == 1
    assert provider.calls == 1
    card = cards.get_for_unit("pu-valid", "open-v0")
    assert card["id"] == technique_card_id("pu-valid", "open-v0")
    assert card["job_id"] == first.reports[0].job_id
    assert jobs.get(card["job_id"])["status"] == "succeeded"

    second = extract_cards(None, deps=deps)
    assert second.skipped == 1
    assert provider.calls == 1


def test_extract_cards_refuses_non_validated_unit_before_provider_call(tmp_path: Path) -> None:
    _, provider, _, _, _, deps = card_env(tmp_path)
    with pytest.raises(CardError, match="require validated"):
        extract_cards(["pu-proposed"], deps=deps)
    assert provider.calls == 0


def test_technique_card_budget_exhaustion_pauses(tmp_path: Path) -> None:
    _, provider, jobs, _, cards, deps = card_env(
        tmp_path,
        budget=0.000001,
        priced=True,
    )
    report = extract_cards(["pu-valid"], deps=deps)
    assert report.status == "paused" and report.paused == 1
    assert provider.calls == 0
    assert cards.list_all() == []
    card_jobs = jobs.list_for_task("technique_cards")
    assert len(card_jobs) == 1 and card_jobs[0]["status"] == "paused"


def test_malformed_card_fails_job_without_persistence(tmp_path: Path) -> None:
    _, provider, jobs, _, cards, deps = card_env(tmp_path, output="not-json")
    report = extract_cards(["pu-valid"], deps=deps)
    assert report.failed == 1 and report.status == "partial"
    assert provider.calls == 1 and cards.list_all() == []
    job = jobs.get(report.reports[0].job_id)
    assert job["status"] == "failed"
    assert job["error_code"] == "MalformedResponseError"
