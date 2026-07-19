"""Resumable technique-card extraction over human-validated ProofUnits."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import ValidationError

from paper_rag.cards.models import BatchReport, CardReport, TechniqueCardPayload
from paper_rag.config import AppConfig, stable_hash
from paper_rag.db import JobsRepo, ProofUnitsRepo, TechniqueCardsRepo
from paper_rag.domain.errors import BudgetExceededError, MalformedResponseError
from paper_rag.errors import CardError, PaperRagError
from paper_rag.policy import PolicyEngine, generate_with_policy
from paper_rag.providers import GenerationRequest, Message, ProviderRegistry

CARD_PROMPT_VERSION = "cards_v1"
TAXONOMY_VERSION = "open-v0"


@dataclass(frozen=True)
class CardDeps:
    config: AppConfig
    engine: PolicyEngine
    providers: ProviderRegistry
    jobs: JobsRepo
    proof_units: ProofUnitsRepo
    cards: TechniqueCardsRepo
    collection: str | None = None
    prompt_version: str = CARD_PROMPT_VERSION
    taxonomy_version: str = TAXONOMY_VERSION


def technique_card_id(proof_unit_id: str, taxonomy_version: str) -> str:
    return (
        "tc-"
        + stable_hash({"proof_unit_id": proof_unit_id, "taxonomy_version": taxonomy_version})[:16]
    )


def _request(unit: sqlite3.Row, deps: CardDeps) -> GenerationRequest:
    unit_hash = stable_hash(
        {
            "proof_unit_id": unit["id"],
            "statement_text": unit["statement_text"],
            "proof_text": unit["proof_text"],
            "parser_version": unit["parser_version"],
        }
    )
    return GenerationRequest(
        task="technique_cards",
        system=(
            "Extract a concise technique card from the validated proof. Return only JSON with "
            "keys techniques (non-empty string list), summary, evidence_quotes (exact excerpts), "
            f"and taxonomy_version set to {deps.taxonomy_version}."
        ),
        messages=[
            Message(
                role="user",
                content=(f"Statement:\n{unit['statement_text']}\n\nProof:\n{unit['proof_text']}"),
            )
        ],
        max_tokens=1024,
        metadata={
            "proof_unit_id": unit["id"],
            "input_content_hash": unit_hash,
            "parser_version": unit["parser_version"],
            "prompt_version": deps.prompt_version,
            "taxonomy_version": deps.taxonomy_version,
        },
    )


def _parse_payload(value: Any, unit: sqlite3.Row, deps: CardDeps) -> TechniqueCardPayload:
    raw = value
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise MalformedResponseError(
                f"technique-card response is not valid JSON: {exc.msg}"
            ) from exc
    try:
        payload = TechniqueCardPayload.model_validate(raw)
    except ValidationError as exc:
        raise MalformedResponseError(f"invalid technique-card response: {exc}") from exc
    if payload.taxonomy_version != deps.taxonomy_version:
        raise MalformedResponseError(
            f"technique-card taxonomy {payload.taxonomy_version} does not match "
            f"{deps.taxonomy_version}"
        )
    source = f"{unit['statement_text']}\n{unit['proof_text']}"
    missing = [quote for quote in payload.evidence_quotes if quote not in source]
    if missing:
        raise MalformedResponseError("technique-card evidence quote is not in the ProofUnit")
    return payload


def _extract_one(unit: sqlite3.Row, deps: CardDeps, *, resume: bool) -> CardReport:
    unit_id = str(unit["id"])
    job_id: str | None = None
    try:
        if deps.providers.prompt_version != deps.prompt_version:
            raise CardError("CardDeps.prompt_version must match ProviderRegistry.prompt_version")
        request = _request(unit, deps)
        decision = deps.engine.decide("technique_cards", deps.collection)
        model_id = decision.chain[0]
        job_id, _ = deps.providers.ensure_job(model_id, request)
        job = deps.jobs.get(job_id)
        metadata = json.loads(job["metadata_json"] or "{}") if job is not None else {}
        card_id = technique_card_id(unit_id, deps.taxonomy_version)
        if (
            resume
            and job is not None
            and job["status"] == "succeeded"
            and metadata.get("card_persisted")
            and deps.cards.get_for_unit(unit_id, deps.taxonomy_version) is not None
        ):
            return CardReport(
                proof_unit_id=unit_id,
                status="skipped",
                job_id=job_id,
                card_id=card_id,
            )

        result = generate_with_policy(
            deps.engine,
            deps.providers,
            "technique_cards",
            request,
            deps.collection,
        )
        if result.job_id is not None and result.job_id != job_id:
            raise MalformedResponseError("provider result job does not match card job")
        payload = _parse_payload(
            result.structured_output if result.structured_output is not None else result.text,
            unit,
            deps,
        )
        deps.cards.add(
            card_id=card_id,
            proof_unit_id=unit_id,
            job_id=job_id,
            techniques=payload.techniques,
            summary=payload.summary,
            evidence_quotes=payload.evidence_quotes,
            taxonomy_version=payload.taxonomy_version,
            metadata={"provider_record_id": result.record_id},
        )
        deps.jobs.merge_metadata(
            job_id,
            {"card_persisted": True, "card_id": card_id},
        )
        return CardReport(
            proof_unit_id=unit_id,
            status="succeeded",
            job_id=job_id,
            card_id=card_id,
        )
    except BudgetExceededError as exc:
        paused = deps.config.tasks["technique_cards"].on_exhaustion == "pause"
        if job_id is not None:
            deps.jobs.finish(
                job_id,
                status="paused" if paused else "failed",
                error_code=type(exc).__name__,
                error_message=str(exc),
            )
        return CardReport(
            proof_unit_id=unit_id,
            status="paused" if paused else "failed",
            job_id=job_id,
            error=str(exc),
        )
    except PaperRagError as exc:
        if job_id is not None:
            deps.jobs.finish(
                job_id,
                status="failed",
                error_code=type(exc).__name__,
                error_message=str(exc),
            )
        return CardReport(
            proof_unit_id=unit_id,
            status="failed",
            job_id=job_id,
            error=f"{type(exc).__name__}: {exc}",
        )


def extract_cards(
    unit_ids: list[str] | None,
    *,
    deps: CardDeps,
    resume: bool = True,
) -> BatchReport:
    if unit_ids is None:
        units = deps.proof_units.list_by_status("validated")
    else:
        units = []
        for unit_id in dict.fromkeys(unit_ids):
            unit = deps.proof_units.get(unit_id)
            if unit is None:
                raise CardError(f"proof unit not found: {unit_id}")
            units.append(unit)
    disallowed = [str(unit["id"]) for unit in units if unit["status"] != "validated"]
    if disallowed:
        raise CardError(f"technique cards require validated ProofUnits: {disallowed}")

    reports: list[CardReport] = []
    for unit in units:
        report = _extract_one(unit, deps, resume=resume)
        reports.append(report)
        if report.status == "paused":
            break
    succeeded = sum(report.status == "succeeded" for report in reports)
    skipped = sum(report.status == "skipped" for report in reports)
    failed = sum(report.status == "failed" for report in reports)
    paused = sum(report.status == "paused" for report in reports)
    status: Literal["ok", "partial", "paused"]
    status = "paused" if paused else ("partial" if failed else "ok")
    return BatchReport(
        requested=len(units),
        succeeded=succeeded,
        skipped=skipped,
        failed=failed,
        paused=paused,
        status=status,
        reports=reports,
    )
