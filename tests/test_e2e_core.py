from pathlib import Path

import pytest

from paper_rag.config import AppConfig, ChunkingConfig
from paper_rag.core import (
    AskDeps,
    DeterministicHashEmbedder,
    VectorStore,
    ask,
    chunk_paper,
    ingest_pdf,
    retrieve,
)
from paper_rag.policy import PolicyEngine
from paper_rag.providers import GenerationRequest, GenerationResult

FIXTURES = Path(__file__).parent / "fixtures"


class AnsweringRegistry:
    def __init__(self) -> None:
        self.requests: list[GenerationRequest] = []

    def generate(
        self,
        model_id: str,
        request: GenerationRequest,
        *,
        fallback_used: bool = False,
    ) -> GenerationResult:
        self.requests.append(request)
        return GenerationResult(
            text="The universal property gives the canonical correspondence [1].",
            model_id=model_id,
            requested_model_id=model_id,
            provider="fake",
            input_tokens=10,
            output_tokens=8,
            stop_reason="stop",
            latency_ms=1,
            record_id=42,
        )


def config(tmp_path: Path) -> AppConfig:
    path = tmp_path / "config.yaml"
    path.write_text(
        """
providers:
  fake: {type: openai-compatible, base_url: http://localhost:1/v1, requires_api_key: false}
models:
  fake/model: {provider: fake, retention_class: local-only}
tasks:
  ask: {models: [fake/model]}
"""
    )
    # S01: tests legitimately exercise remote RAG; enable it (test only).
    from tests._capabilities import enable_all_capabilities

    return enable_all_capabilities(AppConfig.load(path, env={}))


@pytest.fixture
def indexed_store(tmp_path: Path):  # type: ignore[no-untyped-def]
    papers = [
        ingest_pdf(FIXTURES / name)
        for name in ("category-theory.pdf", "topology.pdf", "computability.pdf")
    ]
    chunks = [
        chunk
        for paper in papers
        for chunk in chunk_paper(paper, ChunkingConfig(size=220, overlap=30))
    ]
    store = VectorStore(tmp_path / "chroma", DeterministicHashEmbedder())
    first = store.add_chunks(chunks)
    return store, papers, chunks, first


def test_ingest_uses_all_pages_and_stable_content_id() -> None:
    first = ingest_pdf(FIXTURES / "category-theory.pdf")
    second = ingest_pdf(FIXTURES / "category-theory.pdf")
    assert first.id == second.id == "fea3204fba683886"
    assert first.page_count == 2
    assert "Yoneda lemma" in first.text
    assert "Theorem 4.2" in first.text
    assert first.authors == ["Ada Category"]


def test_chunk_ids_are_stable() -> None:
    paper = ingest_pdf(FIXTURES / "topology.pdf")
    cfg = ChunkingConfig(size=120, overlap=20)
    first = chunk_paper(paper, cfg)
    second = chunk_paper(paper, cfg)
    assert [chunk.id for chunk in first] == [chunk.id for chunk in second]
    assert first[0].id == f"{paper.id}:0000"


def test_index_retrieve_list_and_reconstruct(indexed_store) -> None:  # type: ignore[no-untyped-def]
    store, papers, chunks, first = indexed_store
    assert first.added == len(chunks) and first.existing == 0
    second = store.add_chunks(chunks)
    assert second.added == 0 and second.existing == len(chunks)

    hits = retrieve(store, "Yoneda representable functor natural transformations", 5)
    assert hits[0].paper_id == papers[0].id
    assert len(store.list_papers()) == 3
    reconstructed = store.get_paper_text(papers[0].id)
    assert "Yoneda lemma" in reconstructed and "Theorem 4.2" in reconstructed


def test_ask_uses_policy_and_returns_source_refs(indexed_store, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    store, papers, _, _ = indexed_store
    registry = AnsweringRegistry()
    result = ask(
        "How does the Yoneda lemma use a universal property?",
        deps=AskDeps(
            store=store,
            engine=PolicyEngine(config(tmp_path)),
            providers=registry,  # type: ignore[arg-type]
            top_k=3,
        ),
    )
    assert result.record_id == 42
    assert set(result.model_dump()) == {
        "text",
        "sources",
        "record_id",
        "requested_model_id",
        "effective_model_id",
    }
    assert result.sources[0].paper_id == papers[0].id
    assert "[1]" in result.text
    assert registry.requests[0].task == "ask"
    assert registry.requests[0].metadata["retrieval_context_ids"]
    expected_hits = retrieve(
        store,
        "How does the Yoneda lemma use a universal property?",
        3,
    )
    expected_context = "\n\n".join(
        f"[{index}] {hit.title} ({', '.join(hit.authors) or 'unknown authors'})\n"
        f"chunk={hit.chunk_id}\n{hit.text}"
        for index, hit in enumerate(expected_hits, start=1)
    )
    assert registry.requests[0].messages[0].content == (
        "Question:\nHow does the Yoneda lemma use a universal property?\n\n"
        f"Paper excerpts:\n{expected_context}"
    )
    assert registry.requests[0].metadata == {
        "retrieval_context_ids": [hit.chunk_id for hit in expected_hits],
        "retrieval_mode": "baseline",
    }
