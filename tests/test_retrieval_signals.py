from __future__ import annotations

from pathlib import Path

import pytest

from paper_rag.config import PARSER_VERSION, ChunkingConfig
from paper_rag.core import (
    DeterministicHashEmbedder,
    VectorStore,
    chunk_paper,
    ingest_pdf,
)
from paper_rag.db import Database
from paper_rag.retrieval import (
    ChunkFtsIndex,
    LexicalSignal,
    SyncDeps,
    escape_fts_query,
    rebuild_lexical_index,
)

FIXTURES = Path(__file__).parent / "fixtures"
CHUNKING = ChunkingConfig(size=220, overlap=30)
FIXTURE_NAMES = ("category-theory.pdf", "topology.pdf", "computability.pdf")


def lexical_env(tmp_path: Path):  # type: ignore[no-untyped-def]
    database = Database(tmp_path / "lexical.sqlite3")
    database.migrate()
    index = ChunkFtsIndex(database.connect())
    store = VectorStore(tmp_path / "chroma", DeterministicHashEmbedder(), fts=index)
    papers = {}
    chunk_counts = 0
    for name in FIXTURE_NAMES:
        paper = ingest_pdf(FIXTURES / name)
        papers[name] = paper
        chunks = chunk_paper(paper, CHUNKING)
        chunk_counts += len(chunks)
        store.add_chunks(chunks)
    return database, index, store, papers, chunk_counts


def test_add_chunks_feeds_chunk_fts_idempotently(tmp_path: Path) -> None:
    _, index, store, papers, chunk_counts = lexical_env(tmp_path)
    assert index.count() == chunk_counts

    paper = papers["category-theory.pdf"]
    report = store.add_chunks(chunk_paper(paper, CHUNKING))
    assert report.added == 0
    assert index.count() == chunk_counts  # re-adding changes nothing

    hits = index.search("Yoneda lemma", top_k=5)
    assert hits
    hit = hits[0]
    assert hit.signal == "lexical"
    assert hit.rank == 1
    assert hit.paper_id == paper.id
    assert hit.chunk_id is not None
    assert hit.parser_version == PARSER_VERSION
    assert hit.start_index >= 0


def test_lexical_ranking_is_deterministic_and_relevant(tmp_path: Path) -> None:
    _, index, _, papers, _ = lexical_env(tmp_path)
    signal = LexicalSignal(index)

    yoneda = signal.retrieve("Yoneda lemma representable functor", top_k=5)
    assert yoneda
    assert yoneda[0].paper_id == papers["category-theory.pdf"].id
    assert [hit.rank for hit in yoneda] == list(range(1, len(yoneda) + 1))

    subcover = signal.retrieve("finite subcover open cover compact", top_k=5)
    assert subcover
    assert subcover[0].paper_id == papers["topology.pdf"].id

    again = signal.retrieve("Yoneda lemma representable functor", top_k=5)
    assert [(hit.chunk_id, hit.rank, hit.score) for hit in again] == [
        (hit.chunk_id, hit.rank, hit.score) for hit in yoneda
    ]


def test_lexical_empty_index_returns_no_hits(tmp_path: Path) -> None:
    database = Database(tmp_path / "empty.sqlite3")
    database.migrate()
    signal = LexicalSignal(ChunkFtsIndex(database.connect()))
    assert signal.retrieve("anything at all", top_k=5) == []


def test_lexical_hostile_queries_never_raise(tmp_path: Path) -> None:
    _, index, _, _, _ = lexical_env(tmp_path)
    signal = LexicalSignal(index)
    hostile = [
        "a AND (",
        '"unbalanced',
        "* OR NEAR/5",
        'a:"b',
        "NOT",
        "",
        "   ",
        "yoneda OR (lemma AND NOT",
        "))))",
        "^boost field:value",
    ]
    for query in hostile:
        result = signal.retrieve(query, top_k=5)
        assert isinstance(result, list)
    assert escape_fts_query("a AND (") == '"a" "AND"'
    assert escape_fts_query("") == ""
    with pytest.raises(ValueError, match="top_k"):
        signal.retrieve("yoneda", top_k=0)


def test_rebuild_lexical_index_restores_and_is_noop_second_run(tmp_path: Path) -> None:
    database, index, store, papers, chunk_counts = lexical_env(tmp_path)
    deps = SyncDeps(conn=database.connect(), store=store)

    assert index.clear() == chunk_counts
    assert index.count() == 0
    report = rebuild_lexical_index(deps=deps)
    assert report.added == chunk_counts
    assert report.removed == 0
    assert report.total == chunk_counts

    hits = index.search("Yoneda lemma", top_k=1)
    assert hits and hits[0].paper_id == papers["category-theory.pdf"].id

    second = rebuild_lexical_index(deps=deps)
    assert second.added == 0
    assert second.updated == 0
    assert second.removed == 0
    assert second.total == chunk_counts


def test_store_without_fts_sink_keeps_baseline_behavior(tmp_path: Path) -> None:
    database = Database(tmp_path / "plain.sqlite3")
    database.migrate()
    index = ChunkFtsIndex(database.connect())
    store = VectorStore(tmp_path / "chroma", DeterministicHashEmbedder())  # no fts
    paper = ingest_pdf(FIXTURES / "category-theory.pdf")
    chunks = chunk_paper(paper, CHUNKING)
    report = store.add_chunks(chunks)
    assert report.added == len(chunks)
    assert index.count() == 0  # untouched without a sink
    assert store.query("Yoneda lemma", top_k=3)
