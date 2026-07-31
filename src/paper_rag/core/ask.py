"""Retrieval-augmented generation; provider selection stays in policy/."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from paper_rag.config import idempotency_key, stable_hash
from paper_rag.core.models import AbstentionAnswer, Answer, SourceRef
from paper_rag.domain.capabilities import assert_remote_rag_allowed
from paper_rag.core.retrieval import retrieve
from paper_rag.core.vectorstore import VectorStore
from paper_rag.db import JobsRepo
from paper_rag.errors import ConfigError
from paper_rag.policy import PolicyEngine, generate_with_policy
from paper_rag.providers import GenerationRequest, Message, ProviderRegistry
from paper_rag.retrieval import FusionDeps, FusionResult, fused_retrieve


@dataclass(frozen=True)
class AskDeps:
    store: VectorStore
    engine: PolicyEngine
    providers: ProviderRegistry | None
    top_k: int = 5
    collection: str | None = None
    mode: Literal["baseline", "fusion"] = "baseline"
    fusion: FusionDeps | None = None
    provider_factory: Callable[[], ProviderRegistry] | None = None
    jobs: JobsRepo | None = None
    project_id: str | None = None
    prompt_version: str = "ask-v1"


def _source_refs(hits) -> list[SourceRef]:  # type: ignore[no-untyped-def]
    refs: dict[str, SourceRef] = {}
    for hit in hits:
        if hit.paper_id not in refs:
            refs[hit.paper_id] = SourceRef(
                paper_id=hit.paper_id,
                title=hit.title,
                authors=hit.authors,
            )
        refs[hit.paper_id].chunk_ids.append(hit.chunk_id)
    return list(refs.values())


def _providers(deps: AskDeps) -> ProviderRegistry:
    if deps.providers is not None:
        return deps.providers
    if deps.provider_factory is not None:
        return deps.provider_factory()
    raise ConfigError("ask generation requires a provider registry")


def _fusion_context(result: FusionResult, deps: AskDeps) -> tuple[str, list[SourceRef], list[str]]:
    if deps.fusion is None:
        raise ConfigError("fusion ask requires FusionDeps")
    papers = {paper.paper_id: paper for paper in deps.store.list_papers()}
    refs: dict[str, SourceRef] = {}
    excerpts: list[str] = []
    context_ids: list[str] = []
    raw_hits = [hit for ranklist in result.ranklists.values() for hit in ranklist]
    for index, candidate in enumerate(result.candidates, start=1):
        unit = deps.fusion.proof_units.get(candidate.candidate_id)
        if unit is not None and unit["status"] == "validated":
            text = f"{unit['statement_text']}\n{unit['proof_text']}"
        else:
            carrier = next(
                (hit for hit in raw_hits if hit.chunk_id == candidate.candidate_id),
                None,
            )
            text = carrier.text if carrier is not None else ""
        summary = papers.get(candidate.paper_id)
        title = summary.title if summary is not None else candidate.paper_id
        authors = summary.authors if summary is not None else []
        excerpts.append(
            f"[{index}] {title} ({', '.join(authors) or 'unknown authors'})\n"
            f"candidate={candidate.candidate_id} "
            f"rrf={candidate.fused_score:.8f} ranks={candidate.per_signal_rank}\n{text}"
        )
        ref = refs.setdefault(
            candidate.paper_id,
            SourceRef(paper_id=candidate.paper_id, title=title, authors=authors),
        )
        ref.chunk_ids.append(candidate.candidate_id)
        context_ids.append(candidate.candidate_id)
    return "\n\n".join(excerpts), list(refs.values()), context_ids


def _record_gate_abstention(
    question: str,
    result: FusionResult,
    *,
    deps: AskDeps,
) -> str:
    if deps.jobs is None or deps.project_id is None:
        raise ConfigError("fusion abstention requires jobs and project_id for traceability")
    gate = result.gate.model_dump(mode="json")
    input_hash = stable_hash({"question": question})
    job_key = idempotency_key(
        task_name="ask",
        input_content_hash=input_hash,
        prompt_version=deps.prompt_version,
        requested_model_id="",
        generation_parameters={
            "retrieval_mode": "fusion",
            "fusion": deps.engine.config.retrieval.fusion.model_dump(mode="json"),
            "gate": deps.engine.config.retrieval.gate.model_dump(mode="json"),
        },
        relevant_config_hash=deps.engine.config.config_hash,
    )
    job_id, _ = deps.jobs.get_or_create(
        project_id=deps.project_id,
        task_name="ask",
        idempotency_key=job_key,
        requested_model_id=None,
        prompt_version=deps.prompt_version,
        config_hash=deps.engine.config.config_hash,
        input_content_hash=input_hash,
        metadata={
            "gate_decision": gate,
            "provider_call_skipped": True,
            "retrieval_context_ids": [candidate.candidate_id for candidate in result.candidates],
            "retrieval_mode": "fusion",
        },
    )
    deps.jobs.merge_metadata(
        job_id,
        {
            "gate_decision": gate,
            "provider_call_skipped": True,
            "retrieval_mode": "fusion",
        },
    )
    deps.jobs.finish(job_id, status="succeeded")
    return job_id


def ask(question: str, *, deps: AskDeps) -> Answer | AbstentionAnswer:
    # S01 containment: retrieval scope is unproven for every collection (S03 adds
    # CollectionScope), so remote RAG generation fails closed regardless of the
    # collection's displayed visibility. Read config through the engine, which is
    # always present and holds the same AppConfig the policy/routing decisions use.
    assert_remote_rag_allowed(deps.engine.config)
    if deps.mode == "fusion":
        if deps.fusion is None:
            raise ConfigError("fusion ask requires FusionDeps")
        result = fused_retrieve(question, deps=deps.fusion)
        if result.gate.abstain:
            job_id = _record_gate_abstention(question, result, deps=deps)
            return AbstentionAnswer(
                text=(
                    "I cannot answer from the indexed papers because the experimental "
                    f"relevance gate abstained ({result.gate.reason})."
                ),
                sources=[],
                job_id=job_id,
                gate_decision=result.gate.model_dump(mode="json"),
            )
        context, sources, context_ids = _fusion_context(result, deps)
        request = GenerationRequest(
            task="ask",
            system=(
                "Answer only from the supplied paper excerpts. Cite supporting excerpts "
                "with bracketed source numbers such as [1]. If the context is insufficient, "
                "say so explicitly."
            ),
            messages=[
                Message(
                    role="user",
                    content=f"Question:\n{question}\n\nPaper excerpts:\n{context or '(none)'}",
                )
            ],
            metadata={
                "gate_decision": result.gate.model_dump(mode="json"),
                "retrieval_context_ids": context_ids,
                "retrieval_mode": "fusion",
            },
        )
        generated = generate_with_policy(
            deps.engine,
            _providers(deps),
            "ask",
            request,
            deps.collection,
        )
        if deps.jobs is not None and generated.job_id is not None:
            deps.jobs.merge_metadata(
                generated.job_id,
                {
                    "gate_decision": result.gate.model_dump(mode="json"),
                    "retrieval_context_ids": context_ids,
                    "retrieval_mode": "fusion",
                },
            )
        return Answer(
            text=generated.text,
            sources=sources,
            record_id=generated.record_id,
            requested_model_id=generated.requested_model_id,
            effective_model_id=generated.model_id,
        )

    hits = retrieve(deps.store, question, deps.top_k)
    context = "\n\n".join(
        f"[{index}] {hit.title} ({', '.join(hit.authors) or 'unknown authors'})\n"
        f"chunk={hit.chunk_id}\n{hit.text}"
        for index, hit in enumerate(hits, start=1)
    )
    request = GenerationRequest(
        task="ask",
        system=(
            "Answer only from the supplied paper excerpts. Cite supporting excerpts "
            "with bracketed source numbers such as [1]. If the context is insufficient, "
            "say so explicitly."
        ),
        messages=[
            Message(
                role="user",
                content=f"Question:\n{question}\n\nPaper excerpts:\n{context or '(none)'}",
            )
        ],
        metadata={
            "retrieval_context_ids": [hit.chunk_id for hit in hits],
            "retrieval_mode": "baseline",
        },
    )
    generated = generate_with_policy(
        deps.engine,
        _providers(deps),
        "ask",
        request,
        deps.collection,
    )
    return Answer(
        text=generated.text,
        sources=_source_refs(hits),
        record_id=generated.record_id,
        requested_model_id=generated.requested_model_id,
        effective_model_id=generated.model_id,
    )
