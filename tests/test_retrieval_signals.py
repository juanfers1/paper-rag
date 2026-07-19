from __future__ import annotations

from pathlib import Path

import pytest

from paper_rag.config import PARSER_VERSION, AppConfig, ChunkingConfig
from paper_rag.core import (
    DeterministicHashEmbedder,
    VectorStore,
    chunk_paper,
    ingest_pdf,
)
from paper_rag.db import (
    Database,
    JobsRepo,
    ProofUnitsRepo,
    SourceDocumentsRepo,
    ensure_bootstrap,
)
from paper_rag.retrieval import (
    STATEMENTS_COLLECTION,
    ChunkFtsIndex,
    EmbeddingIndex,
    LexicalSignal,
    StatementSignal,
    SyncDeps,
    escape_fts_query,
    rebuild_lexical_index,
    sync_statement_index,
)
from paper_rag.segmentation import proof_unit_id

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


STATEMENT_TERMS = {"category-theory.pdf": "Yoneda", "topology.pdf": "finite subcover"}


def statement_env(tmp_path: Path):  # type: ignore[no-untyped-def]
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
providers:
  fake: {type: openai-compatible, base_url: http://example.invalid, requires_api_key: false}
models:
  fake/model: {provider: fake, retention_class: local-only}
tasks:
  evaluation: {fallback_disabled: true}
"""
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "statements.sqlite3")
    database.migrate()
    ids = ensure_bootstrap(database.connect(), config)
    documents = SourceDocumentsRepo(database.connect())
    jobs = JobsRepo(database.connect())
    units = ProofUnitsRepo(database.connect())
    index = EmbeddingIndex(
        tmp_path / "chroma", DeterministicHashEmbedder(), STATEMENTS_COLLECTION
    )
    papers = {}
    unit_ids = {}
    for name, term in STATEMENT_TERMS.items():
        paper = ingest_pdf(FIXTURES / name)
        papers[name] = paper
        document_id = documents.upsert(
            collection_id=ids["default_collection_id"],
            external_id=paper.id,
            title=paper.title,
            content_hash=paper.content_hash,
            metadata={"source_path": str(paper.source_path)},
        )
        job_id, _ = jobs.get_or_create(
            project_id=ids["project_id"],
            task_name="segmentation",
            idempotency_key=f"stmt-{paper.id}",
            requested_model_id="fake/model",
            prompt_version="seg_v1",
            config_hash=config.config_hash,
            input_content_hash=paper.content_hash,
        )
        start = paper.text.find(term)
        assert start > 0, f"{term} not found in {name}"
        statement_end = start + 60
        proof_end = statement_end + 80
        unit_id = proof_unit_id(paper.id, start, proof_end, PARSER_VERSION)
        unit_ids[name] = unit_id
        units.add_proposed(
            unit_id=unit_id,
            source_document_id=document_id,
            paper_id=paper.id,
            statement_text=paper.text[start:statement_end],
            proof_text=paper.text[statement_end:proof_end],
            char_start=start,
            char_end=proof_end,
            statement_char_start=start,
            statement_char_end=statement_end,
            proof_char_start=statement_end,
            proof_char_end=proof_end,
            statement_kind="other",
            parser_version=PARSER_VERSION,
            job_id=job_id,
        )
    deps = SyncDeps(
        conn=database.connect(),
        store=VectorStore(tmp_path / "chunks", DeterministicHashEmbedder()),
        proof_units=units,
        statements_index=index,
    )
    return units, index, deps, papers, unit_ids


def test_sync_statement_index_upserts_only_validated_and_is_noop_second_run(
    tmp_path: Path,
) -> None:
    units, index, deps, _, unit_ids = statement_env(tmp_path)

    report = sync_statement_index(deps=deps)
    assert (report.added, report.total) == (0, 0)  # nothing validated yet
    assert index.documents() == {}

    units.set_review(
        unit_ids["category-theory.pdf"],
        status="validated",
        review_metadata={"reviewer": "owner"},
    )
    first = sync_statement_index(deps=deps)
    assert (first.added, first.updated, first.removed, first.total) == (1, 0, 0, 1)
    second = sync_statement_index(deps=deps)
    assert (second.added, second.updated, second.removed, second.total) == (0, 0, 0, 1)


def test_rejected_units_leave_the_statement_index(tmp_path: Path) -> None:
    units, _, deps, _, unit_ids = statement_env(tmp_path)
    for unit_id in unit_ids.values():
        units.set_review(unit_id, status="validated", review_metadata={"reviewer": "owner"})
    assert sync_statement_index(deps=deps).added == 2

    units.set_review(
        unit_ids["topology.pdf"],
        status="rejected",
        review_metadata={"reviewer": "owner"},
    )
    report = sync_statement_index(deps=deps)
    assert (report.removed, report.total) == (1, 1)

    signal = StatementSignal(deps.statements_index, units)  # type: ignore[arg-type]
    hits = signal.retrieve("finite subcover compact open", top_k=5)
    assert all(hit.proof_id != unit_ids["topology.pdf"] for hit in hits)


def test_statement_signal_ranks_relevant_statement_top(tmp_path: Path) -> None:
    units, _, deps, _, unit_ids = statement_env(tmp_path)
    for unit_id in unit_ids.values():
        units.set_review(unit_id, status="validated", review_metadata={"reviewer": "owner"})
    sync_statement_index(deps=deps)

    signal = StatementSignal(deps.statements_index, units)  # type: ignore[arg-type]
    hits = signal.retrieve("Yoneda lemma representable functor", top_k=5)
    assert hits
    top = hits[0]
    assert top.signal == "statement"
    assert top.rank == 1
    assert top.proof_id == unit_ids["category-theory.pdf"]
    assert top.paper_id is not None
    assert "Yoneda" in top.text
    assert top.parser_version == PARSER_VERSION
    assert [hit.rank for hit in hits] == list(range(1, len(hits) + 1))


def test_statement_signal_empty_data_degrades(tmp_path: Path) -> None:
    units, index, _, _, _ = statement_env(tmp_path)
    signal = StatementSignal(index, units)
    assert signal.retrieve("Yoneda lemma", top_k=5) == []


def test_statement_signal_filters_stale_index_entries(tmp_path: Path) -> None:
    units, index, deps, _, unit_ids = statement_env(tmp_path)
    units.set_review(
        unit_ids["category-theory.pdf"],
        status="validated",
        review_metadata={"reviewer": "owner"},
    )
    sync_statement_index(deps=deps)
    # Canonical SQLite wins over derived-index drift: this ghost id is unknown there.
    index.upsert([("ghost-unit", "Yoneda ghost correspondence", {"paper_id": "ghost"})])

    signal = StatementSignal(index, units)
    hits = signal.retrieve("Yoneda ghost correspondence", top_k=5)
    assert [hit.proof_id for hit in hits] == [unit_ids["category-theory.pdf"]]
    assert hits[0].rank == 1
