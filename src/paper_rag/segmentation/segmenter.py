"""One-paper ProofUnit segmentation through policy and the shared provider registry."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError

from paper_rag.config import PARSER_VERSION, AppConfig, stable_hash
from paper_rag.core import ingest_pdf
from paper_rag.db import JobsRepo, ProofUnitsRepo, SourceDocumentsRepo
from paper_rag.domain.errors import BudgetExceededError, MalformedResponseError
from paper_rag.errors import IngestError, PaperRagError
from paper_rag.policy import PolicyEngine, generate_with_policy
from paper_rag.providers import GenerationRequest, Message, ProviderRegistry
from paper_rag.segmentation.models import ProofUnit, SegmentationProposal, SegmentReport

SEGMENT_PROMPT_VERSION = "seg_v1"
_PROPOSALS = TypeAdapter(list[SegmentationProposal])


@dataclass(frozen=True)
class SegmentDeps:
    config: AppConfig
    engine: PolicyEngine
    providers: ProviderRegistry
    documents: SourceDocumentsRepo
    jobs: JobsRepo
    proof_units: ProofUnitsRepo
    collection: str | None = None
    parser_version: str = PARSER_VERSION
    prompt_version: str = SEGMENT_PROMPT_VERSION
    resume: bool = True


def proof_unit_id(paper_id: str, char_start: int, char_end: int, parser_version: str) -> str:
    digest = stable_hash(
        {
            "paper_id": paper_id,
            "char_start": char_start,
            "char_end": char_end,
            "parser_version": parser_version,
        }
    )
    return f"pu-{digest[:16]}"


def _load_paper(paper_id: str, deps: SegmentDeps) -> tuple[str, str, str]:
    row = deps.documents.get_by_external_id(paper_id)
    if row is None:
        raise IngestError(f"paper not found in source_documents: {paper_id}")
    metadata = json.loads(row["metadata_json"] or "{}")
    source_path = metadata.get("source_path")
    if not isinstance(source_path, str) or not source_path:
        raise IngestError(f"paper {paper_id} has no source_path in metadata")
    paper = ingest_pdf(Path(source_path))
    if paper.id != paper_id or paper.content_hash != row["content_hash"]:
        raise IngestError(f"paper {paper_id} no longer matches its indexed content hash")
    return str(row["id"]), paper.content_hash, paper.text


def _request(
    paper_id: str,
    content_hash: str,
    text: str,
    deps: SegmentDeps,
) -> GenerationRequest:
    return GenerationRequest(
        task="segmentation",
        system=(
            "Identify theorem-like statements and their proof spans. Return only JSON with "
            'shape {"proposals": [{"statement_span": [start, end], '
            '"proof_span": [start, end], "statement_kind": '
            '"theorem|lemma|proposition|corollary|other"}]}. Offsets are zero-based '
            "Python character offsets into the supplied document. Do not invent text."
        ),
        messages=[Message(role="user", content=f"Document:\n{text}")],
        max_tokens=4096,
        metadata={
            "paper_id": paper_id,
            "content_hash": content_hash,
            "parser_version": deps.parser_version,
            "prompt_version": deps.prompt_version,
        },
    )


def _parse_proposals(value: Any, text: str) -> list[SegmentationProposal]:
    raw = value
    if isinstance(raw, str):
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].startswith("```"):
                lines = lines[:-1]
            cleaned = "\n".join(lines).strip()
        try:
            raw = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise MalformedResponseError(
                f"segmentation response is not valid JSON: {exc.msg}"
            ) from exc
    if isinstance(raw, dict):
        raw = raw.get("proposals")
    try:
        proposals = _PROPOSALS.validate_python(raw)
    except ValidationError as exc:
        raise MalformedResponseError(f"segmentation response has invalid proposals: {exc}") from exc
    for proposal in proposals:
        if proposal.statement_span[1] > len(text) or proposal.proof_span[1] > len(text):
            raise MalformedResponseError(f"segmentation span exceeds document length {len(text)}")
    return proposals


def _persist_proposals(
    proposals: list[SegmentationProposal],
    *,
    source_document_id: str,
    paper_id: str,
    text: str,
    job_id: str,
    deps: SegmentDeps,
) -> list[ProofUnit]:
    units: list[ProofUnit] = []
    seen: set[str] = set()
    for proposal in proposals:
        statement_start, statement_end = proposal.statement_span
        proof_start, proof_end = proposal.proof_span
        char_start = statement_start
        char_end = proof_end
        unit_id = proof_unit_id(paper_id, char_start, char_end, deps.parser_version)
        if unit_id in seen:
            continue
        seen.add(unit_id)
        statement_text = text[statement_start:statement_end]
        proof_text = text[proof_start:proof_end]
        deps.proof_units.add_proposed(
            unit_id=unit_id,
            source_document_id=source_document_id,
            paper_id=paper_id,
            statement_text=statement_text,
            proof_text=proof_text,
            char_start=char_start,
            char_end=char_end,
            statement_char_start=statement_start,
            statement_char_end=statement_end,
            proof_char_start=proof_start,
            proof_char_end=proof_end,
            statement_kind=proposal.statement_kind,
            parser_version=deps.parser_version,
            job_id=job_id,
        )
        units.append(
            ProofUnit(
                id=unit_id,
                paper_id=paper_id,
                statement_text=statement_text,
                proof_text=proof_text,
                char_start=char_start,
                char_end=char_end,
                parser_version=deps.parser_version,
                status="proposed",
                job_id=job_id,
            )
        )
    return units


def segment_paper(paper_id: str, *, deps: SegmentDeps) -> SegmentReport:
    """Segment one paper; expected per-paper failures are returned, not raised."""
    job_id: str | None = None
    try:
        if deps.providers.prompt_version != deps.prompt_version:
            raise IngestError(
                "SegmentDeps.prompt_version must match ProviderRegistry.prompt_version"
            )
        source_document_id, content_hash, text = _load_paper(paper_id, deps)
        request = _request(paper_id, content_hash, text, deps)
        decision = deps.engine.decide("segmentation", deps.collection)
        model_id = decision.chain[0]
        job_id, _ = deps.providers.ensure_job(model_id, request)
        job = deps.jobs.get(job_id)
        metadata = json.loads(job["metadata_json"] or "{}") if job is not None else {}
        if (
            deps.resume
            and job is not None
            and job["status"] == "succeeded"
            and metadata.get("segmentation_persisted")
        ):
            stored_ids = metadata.get("proof_unit_ids")
            unit_ids = (
                [str(unit_id) for unit_id in stored_ids]
                if isinstance(stored_ids, list)
                else [str(row["id"]) for row in deps.proof_units.list_for_job(job_id)]
            )
            return SegmentReport(
                paper_id=paper_id,
                status="skipped",
                job_id=job_id,
                proposed=len(unit_ids),
                proof_unit_ids=unit_ids,
            )

        result = generate_with_policy(
            deps.engine,
            deps.providers,
            "segmentation",
            request,
            deps.collection,
        )
        if result.job_id is not None and result.job_id != job_id:
            raise MalformedResponseError("provider result job does not match segmentation job")
        proposals = _parse_proposals(
            result.structured_output if result.structured_output is not None else result.text,
            text,
        )
        units = _persist_proposals(
            proposals,
            source_document_id=source_document_id,
            paper_id=paper_id,
            text=text,
            job_id=job_id,
            deps=deps,
        )
        deps.jobs.merge_metadata(
            job_id,
            {
                "segmentation_persisted": True,
                "proof_unit_count": len(units),
                "proof_unit_ids": [unit.id for unit in units],
            },
        )
        return SegmentReport(
            paper_id=paper_id,
            status="succeeded",
            job_id=job_id,
            proposed=len(units),
            proof_unit_ids=[unit.id for unit in units],
        )
    except BudgetExceededError as exc:
        if job_id is not None:
            on_exhaustion = deps.config.tasks["segmentation"].on_exhaustion
            deps.jobs.finish(
                job_id,
                status="paused" if on_exhaustion == "pause" else "failed",
                error_code=type(exc).__name__,
                error_message=str(exc),
            )
        paused = deps.config.tasks["segmentation"].on_exhaustion == "pause"
        return SegmentReport(
            paper_id=paper_id,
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
        return SegmentReport(
            paper_id=paper_id,
            status="failed",
            job_id=job_id,
            error=f"{type(exc).__name__}: {exc}",
        )
