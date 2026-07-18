"""Retrieval-augmented generation; provider selection stays in policy/."""

from __future__ import annotations

from dataclasses import dataclass

from paper_rag.core.models import Answer, SourceRef
from paper_rag.core.retrieval import retrieve
from paper_rag.core.vectorstore import VectorStore
from paper_rag.policy import PolicyEngine, generate_with_policy
from paper_rag.providers import GenerationRequest, Message, ProviderRegistry


@dataclass(frozen=True)
class AskDeps:
    store: VectorStore
    engine: PolicyEngine
    providers: ProviderRegistry
    top_k: int = 5
    collection: str | None = None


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


def ask(question: str, *, deps: AskDeps) -> Answer:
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
        metadata={"retrieval_context_ids": [hit.chunk_id for hit in hits]},
    )
    generated = generate_with_policy(
        deps.engine,
        deps.providers,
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
