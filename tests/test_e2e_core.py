import json
from pathlib import Path

import pytest

from paper_rag.collection_scope import resolve_collection_scope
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
from paper_rag.db import Database, JobsRepo, SourceDocumentsRepo, ensure_bootstrap
from paper_rag.policy import PolicyEngine
from paper_rag.providers import GenerationRequest, GenerationResult
from paper_rag.retrieval.context import UNTRUSTED_CONTEXT_END, UNTRUSTED_CONTEXT_START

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
    return AppConfig.load(path, env={})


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
    cfg = config(tmp_path)
    database = Database(tmp_path / "db.sqlite3")
    database.migrate()
    connection = database.connect()
    ids = ensure_bootstrap(connection, cfg)
    documents = SourceDocumentsRepo(connection)
    for paper in papers:
        documents.upsert(
            collection_id=ids["default_collection_id"],
            external_id=paper.id,
            title=paper.title,
            content_hash=paper.content_hash,
            metadata={"authors": paper.authors},
        )
    scope = resolve_collection_scope(
        connection, project_id=ids["project_id"], collection_name="default"
    )
    return store, papers, chunks, first, cfg, connection, scope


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
    store, papers, chunks, first, _cfg, _connection, scope = indexed_store
    assert first.added == len(chunks) and first.existing == 0
    second = store.add_chunks(chunks)
    assert second.added == 0 and second.existing == len(chunks)

    hits = retrieve(store, "Yoneda representable functor natural transformations", 5, scope=scope)
    assert hits[0].paper_id == papers[0].id
    assert len(store.list_papers()) == 3
    reconstructed = store.get_paper_text(papers[0].id)
    assert "Yoneda lemma" in reconstructed and "Theorem 4.2" in reconstructed


def test_ask_uses_policy_and_returns_source_refs(indexed_store, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    store, papers, _, _, cfg, connection, scope = indexed_store
    registry = AnsweringRegistry()
    result = ask(
        "How does the Yoneda lemma use a universal property?",
        deps=AskDeps(
            store=store,
            engine=PolicyEngine(cfg),
            providers=registry,  # type: ignore[arg-type]
            scope=scope,
            connection=connection,
            top_k=3,
            jobs=JobsRepo(connection),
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
        scope=scope,
    )
    prompt = registry.requests[0].messages[0].content
    assert UNTRUSTED_CONTEXT_START in prompt
    payload = prompt.split(UNTRUSTED_CONTEXT_START + "\n", 1)[1].split(
        "\n" + UNTRUSTED_CONTEXT_END, 1
    )[0]
    excerpts = [json.loads(line) for line in payload.splitlines()]
    assert [excerpt["text"] for excerpt in excerpts] == [hit.text for hit in expected_hits]
    assert registry.requests[0].metadata == {
        "retrieval_context_ids": [hit.chunk_id for hit in expected_hits],
        "retrieval_mode": "baseline",
    }
