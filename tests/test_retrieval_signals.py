from __future__ import annotations

import json
from pathlib import Path

import pytest

from paper_rag.collection_scope import CollectionScope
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
    TechniqueCardsRepo,
    ensure_bootstrap,
)
from paper_rag.retrieval import (
    STATEMENTS_COLLECTION,
    TECHNIQUE_CARDS_COLLECTION,
    ChunkFtsIndex,
    EmbeddingIndex,
    LexicalSignal,
    StatementSignal,
    SyncDeps,
    TechniqueSignal,
    card_document,
    escape_fts_query,
    rebuild_lexical_index,
    resync_derived_indexes,
    scope_resync_report,
    sync_statement_index,
    sync_technique_index,
)
from paper_rag.segmentation import proof_unit_id

FIXTURES = Path(__file__).parent / "fixtures"
CHUNKING = ChunkingConfig(size=220, overlap=30)
FIXTURE_NAMES = ("category-theory.pdf", "topology.pdf", "computability.pdf")
TEST_SCOPE = CollectionScope(
    project_id="test-project",
    collection_id="test-collection",
    collection_name="default",
    allowed_models=None,
    allowed_retention_classes=None,
    allowed_paper_ids=frozenset(
        {"fea3204fba683886", "6701bd6f128e28fa", "70d112c8049e1d69", "ghost"}
    ),
)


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

    hits = index.search("Yoneda lemma", top_k=5, scope=TEST_SCOPE)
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

    yoneda = signal.retrieve("Yoneda lemma representable functor", top_k=5, scope=TEST_SCOPE)
    assert yoneda
    assert yoneda[0].paper_id == papers["category-theory.pdf"].id
    assert [hit.rank for hit in yoneda] == list(range(1, len(yoneda) + 1))

    subcover = signal.retrieve("finite subcover open cover compact", top_k=5, scope=TEST_SCOPE)
    assert subcover
    assert subcover[0].paper_id == papers["topology.pdf"].id

    again = signal.retrieve("Yoneda lemma representable functor", top_k=5, scope=TEST_SCOPE)
    assert [(hit.chunk_id, hit.rank, hit.score) for hit in again] == [
        (hit.chunk_id, hit.rank, hit.score) for hit in yoneda
    ]


def test_lexical_empty_index_returns_no_hits(tmp_path: Path) -> None:
    database = Database(tmp_path / "empty.sqlite3")
    database.migrate()
    signal = LexicalSignal(ChunkFtsIndex(database.connect()))
    assert signal.retrieve("anything at all", top_k=5, scope=TEST_SCOPE) == []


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
        result = signal.retrieve(query, top_k=5, scope=TEST_SCOPE)
        assert isinstance(result, list)
    assert escape_fts_query("a AND (") == '"a" "AND"'
    assert escape_fts_query("") == ""
    with pytest.raises(ValueError, match="top_k"):
        signal.retrieve("yoneda", top_k=0, scope=TEST_SCOPE)


def test_rebuild_lexical_index_restores_and_is_noop_second_run(tmp_path: Path) -> None:
    database, index, store, papers, chunk_counts = lexical_env(tmp_path)
    deps = SyncDeps(conn=database.connect(), store=store)

    assert index.clear() == chunk_counts
    assert index.count() == 0
    report = rebuild_lexical_index(deps=deps)
    assert report.added == chunk_counts
    assert report.removed == 0
    assert report.total == chunk_counts

    hits = index.search("Yoneda lemma", top_k=1, scope=TEST_SCOPE)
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
    assert store.query("Yoneda lemma", top_k=3, scope=TEST_SCOPE)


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
    index = EmbeddingIndex(tmp_path / "chroma", DeterministicHashEmbedder(), STATEMENTS_COLLECTION)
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
        source_documents=documents,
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
    hits = signal.retrieve("finite subcover compact open", top_k=5, scope=TEST_SCOPE)
    assert all(hit.proof_id != unit_ids["topology.pdf"] for hit in hits)


def test_statement_signal_ranks_relevant_statement_top(tmp_path: Path) -> None:
    units, _, deps, _, unit_ids = statement_env(tmp_path)
    for unit_id in unit_ids.values():
        units.set_review(unit_id, status="validated", review_metadata={"reviewer": "owner"})
    sync_statement_index(deps=deps)

    signal = StatementSignal(deps.statements_index, units)  # type: ignore[arg-type]
    hits = signal.retrieve("Yoneda lemma representable functor", top_k=5, scope=TEST_SCOPE)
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
    assert signal.retrieve("Yoneda lemma", top_k=5, scope=TEST_SCOPE) == []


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
    hits = signal.retrieve("Yoneda ghost correspondence", top_k=5, scope=TEST_SCOPE)
    assert [hit.proof_id for hit in hits] == [unit_ids["category-theory.pdf"]]
    assert hits[0].rank == 1


CARD_SPECS = {
    "category-theory.pdf": (
        ["universal_property", "yoneda_embedding"],
        "Uses the Yoneda correspondence to move from representable functors to elements.",
    ),
    "topology.pdf": (
        ["finite_subcover"],
        "Compactness turns an open cover into finite data.",
    ),
}


def technique_env(tmp_path: Path):  # type: ignore[no-untyped-def]
    units, _, deps, _, unit_ids = statement_env(tmp_path)
    for unit_id in unit_ids.values():
        units.set_review(unit_id, status="validated", review_metadata={"reviewer": "owner"})
    project = deps.conn.execute("SELECT id FROM projects LIMIT 1").fetchone()
    assert project is not None
    card_job_id, _ = JobsRepo(deps.conn).get_or_create(
        project_id=str(project["id"]),
        task_name="technique_cards",
        idempotency_key="technique-card-fixture",
        requested_model_id="fake/model",
        prompt_version="cards_v1",
        config_hash="fixture-config",
        input_content_hash="fixture-cards",
    )
    cards = TechniqueCardsRepo(deps.conn)
    cards_index = EmbeddingIndex(
        tmp_path / "chroma", DeterministicHashEmbedder(), TECHNIQUE_CARDS_COLLECTION
    )
    card_ids = {}
    for name, (techniques, summary) in CARD_SPECS.items():
        card_id = f"card-{unit_ids[name][:12]}"
        cards.add(
            card_id=card_id,
            proof_unit_id=unit_ids[name],
            job_id=card_job_id,
            techniques=techniques,
            summary=summary,
            evidence_quotes=[summary[:20]],
            taxonomy_version="open-v0",
        )
        card_ids[name] = card_id
    return units, cards, cards_index, deps, unit_ids, card_ids


def technique_deps(
    deps: SyncDeps, cards: TechniqueCardsRepo, cards_index: EmbeddingIndex
) -> SyncDeps:
    return SyncDeps(
        conn=deps.conn,
        store=deps.store,
        proof_units=deps.proof_units,
        cards=cards,
        statements_index=deps.statements_index,
        cards_index=cards_index,
        source_documents=deps.source_documents,
    )


def test_sync_technique_index_mirrors_cards_and_is_noop_second_run(tmp_path: Path) -> None:
    _, cards, cards_index, deps, _, _ = technique_env(tmp_path)
    tdeps = technique_deps(deps, cards, cards_index)
    first = sync_technique_index(deps=tdeps)
    assert (first.added, first.updated, first.removed, first.total) == (2, 0, 0, 2)
    second = sync_technique_index(deps=tdeps)
    assert (second.added, second.updated, second.removed, second.total) == (0, 0, 0, 2)


def test_deleted_cards_leave_the_technique_index(tmp_path: Path) -> None:
    _, cards, cards_index, deps, _, card_ids = technique_env(tmp_path)
    tdeps = technique_deps(deps, cards, cards_index)
    sync_technique_index(deps=tdeps)

    deps.conn.execute("DELETE FROM technique_cards WHERE id=?", (card_ids["topology.pdf"],))
    deps.conn.commit()
    report = sync_technique_index(deps=tdeps)
    assert (report.removed, report.total) == (1, 1)


def test_technique_signal_maps_cards_to_their_proof_units(tmp_path: Path) -> None:
    units, cards, cards_index, deps, unit_ids, _ = technique_env(tmp_path)
    tdeps = technique_deps(deps, cards, cards_index)
    sync_technique_index(deps=tdeps)

    signal = TechniqueSignal(cards_index, cards, units)
    hits = signal.retrieve("yoneda embedding universal property", top_k=5, scope=TEST_SCOPE)
    assert hits
    top = hits[0]
    assert top.signal == "technique"
    assert top.rank == 1
    assert top.proof_id == unit_ids["category-theory.pdf"]
    assert "universal_property" in top.text
    assert top.parser_version == PARSER_VERSION
    assert [hit.rank for hit in hits] == list(range(1, len(hits) + 1))


def test_technique_signal_empty_cards_degrades(tmp_path: Path) -> None:
    units, cards, _, _, _, _ = technique_env(tmp_path)
    # Fresh, unsynced index: no candidates, no error.
    empty_index = EmbeddingIndex(
        tmp_path / "chroma-empty", DeterministicHashEmbedder(), TECHNIQUE_CARDS_COLLECTION
    )
    assert (
        TechniqueSignal(empty_index, cards, units).retrieve("anything", top_k=5, scope=TEST_SCOPE)
        == []
    )


def test_technique_signal_drops_cards_of_rejected_units(tmp_path: Path) -> None:
    units, cards, cards_index, deps, unit_ids, _ = technique_env(tmp_path)
    tdeps = technique_deps(deps, cards, cards_index)
    sync_technique_index(deps=tdeps)

    units.set_review(
        unit_ids["topology.pdf"],
        status="rejected",
        review_metadata={"reviewer": "owner"},
    )
    signal = TechniqueSignal(cards_index, cards, units)
    hits = signal.retrieve("finite subcover compact open", top_k=5, scope=TEST_SCOPE)
    assert all(hit.proof_id != unit_ids["topology.pdf"] for hit in hits)


# --- S03: identity metadata, quarantine, idempotent/resumable scoped resync -------------------


class _CountingEmbedder:
    """Wraps a real embedder and counts embed_documents calls (S03: prove no re-embedding)."""

    def __init__(self, inner: DeterministicHashEmbedder):
        self._inner = inner
        self.embed_documents_calls = 0

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.embed_documents_calls += 1
        return self._inner.embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._inner.embed_query(text)


class _FlakyIndex:
    """Wraps a real EmbeddingIndex; raises once it has applied ``fail_after`` upserted items
    in total, simulating a resync process killed partway through (S03 resumability test)."""

    def __init__(self, inner: EmbeddingIndex, *, fail_after: int):
        self._inner = inner
        self._fail_after = fail_after
        self.applied = 0

    def documents(self) -> dict[str, str]:
        return self._inner.documents()

    def records(self) -> dict[str, tuple[str, dict]]:  # type: ignore[type-arg]
        return self._inner.records()

    def upsert(self, items: list[tuple[str, str, dict]]) -> int:  # type: ignore[type-arg]
        for item in items:
            if self.applied >= self._fail_after:
                raise RuntimeError("simulated crash mid-resync")
            self._inner.upsert([item])
            self.applied += 1
        return len(items)

    def delete(self, ids: list[str]) -> int:
        return self._inner.delete(ids)


def test_resync_derived_indexes_second_identical_run_is_a_no_op(tmp_path: Path) -> None:
    units, cards, cards_index, deps, unit_ids, _ = technique_env(tmp_path)
    tdeps = technique_deps(deps, cards, cards_index)

    first = resync_derived_indexes(deps=tdeps)
    assert first.added == 4  # 2 statements + 2 technique cards
    assert first.quarantined == 0

    second = resync_derived_indexes(deps=tdeps)
    assert (second.added, second.updated, second.removed, second.quarantined) == (0, 0, 0, 0)
    assert second.total == first.total


def test_scope_resync_report_dry_run_never_writes(tmp_path: Path) -> None:
    units, cards, cards_index, deps, unit_ids, _ = technique_env(tmp_path)
    tdeps = technique_deps(deps, cards, cards_index)

    report = scope_resync_report(deps=tdeps)
    assert report.added == 4  # what WOULD happen
    assert tdeps.statements_index.documents() == {}  # but nothing was written
    assert tdeps.cards_index.documents() == {}

    applied = resync_derived_indexes(deps=tdeps)
    assert applied.added == 4
    assert tdeps.statements_index.documents() != {}


def test_resync_derived_indexes_is_resumable_after_a_simulated_crash(tmp_path: Path) -> None:
    units, index, deps, _, unit_ids = statement_env(tmp_path)
    for unit_id in unit_ids.values():
        units.set_review(unit_id, status="validated", review_metadata={"reviewer": "owner"})

    flaky = _FlakyIndex(index, fail_after=1)
    crashy_deps = SyncDeps(
        conn=deps.conn,
        store=deps.store,
        proof_units=deps.proof_units,
        cards=TechniqueCardsRepo(deps.conn),
        statements_index=flaky,  # type: ignore[arg-type]
        cards_index=EmbeddingIndex(
            tmp_path / "cards-empty", DeterministicHashEmbedder(), TECHNIQUE_CARDS_COLLECTION
        ),
        source_documents=deps.source_documents,
    )
    with pytest.raises(RuntimeError, match="simulated crash"):
        resync_derived_indexes(deps=crashy_deps)
    assert flaky.applied == 1  # only one of the two candidates made it through

    # Re-run against the same (still-flaky, but now past its failure budget) wrapper, then
    # verify the real underlying index converged to the full desired state.
    flaky._fail_after = 10  # "restart": the next process would not carry the old budget
    resync_derived_indexes(deps=crashy_deps)
    assert set(index.documents()) == set(unit_ids.values())

    # A subsequent, uninterrupted resync converges to the identical end state.
    fresh_index = EmbeddingIndex(
        tmp_path / "chunks-fresh-check", DeterministicHashEmbedder(), STATEMENTS_COLLECTION
    )
    fresh_deps = SyncDeps(
        conn=deps.conn,
        store=deps.store,
        proof_units=deps.proof_units,
        cards=TechniqueCardsRepo(deps.conn),
        statements_index=fresh_index,
        cards_index=EmbeddingIndex(
            tmp_path / "cards-empty-2", DeterministicHashEmbedder(), TECHNIQUE_CARDS_COLLECTION
        ),
        source_documents=deps.source_documents,
    )
    resync_derived_indexes(deps=fresh_deps)
    assert set(fresh_index.documents()) == set(index.documents())


@pytest.mark.security_regression
def test_statement_index_upgrades_legacy_entries_missing_identity_metadata(
    tmp_path: Path,
) -> None:
    """[P1] ``_classify`` used to diff only document text (``EmbeddingIndex.documents()``); a
    legacy (pre-S03) index entry whose statement text is unchanged but whose metadata still
    lacks ``source_document_id``/``paper_id`` was therefore reported as already-current and
    never upserted. Both the dry-run report and the real resync must flag this as an update,
    and the applied metadata must actually gain the new identity fields."""
    units, index, deps, _, unit_ids = statement_env(tmp_path)
    unit_id = unit_ids["category-theory.pdf"]
    units.set_review(unit_id, status="validated", review_metadata={"reviewer": "owner"})
    unit = units.get(unit_id)
    assert unit is not None

    # Simulate legacy (pre-S03) index state: text already correct, metadata missing identity.
    index.upsert([(unit_id, str(unit["statement_text"]), {"paper_id": str(unit["paper_id"])})])
    assert index.documents()[unit_id] == str(unit["statement_text"])  # text alone looks current

    dry_run_deps = SyncDeps(
        conn=deps.conn,
        store=deps.store,
        proof_units=deps.proof_units,
        cards=TechniqueCardsRepo(deps.conn),
        statements_index=index,
        cards_index=EmbeddingIndex(
            tmp_path / "cards-empty-dry", DeterministicHashEmbedder(), TECHNIQUE_CARDS_COLLECTION
        ),
        source_documents=deps.source_documents,
    )
    dry_run = scope_resync_report(deps=dry_run_deps)
    assert dry_run.updated == 1  # not zero: metadata-only drift must still count as an update
    assert index.records()[unit_id][1] == {"paper_id": str(unit["paper_id"])}  # dry run: no write

    report = sync_statement_index(deps=deps)
    assert report.updated == 1
    _, metadata = index.records()[unit_id]
    assert metadata["source_document_id"] == str(unit["source_document_id"])
    assert metadata["paper_id"] == str(unit["paper_id"])

    second = sync_statement_index(deps=deps)
    assert (second.added, second.updated, second.removed) == (0, 0, 0)


@pytest.mark.security_regression
def test_technique_index_upgrades_legacy_entries_missing_identity_metadata(
    tmp_path: Path,
) -> None:
    """[P1] Same defect as the statement-index case, for ``technique_cards_idx``: a legacy
    card entry with unchanged document text but no ``paper_id``/``source_document_id`` metadata
    must be classified and applied as an update, not silently treated as current."""
    _, cards, cards_index, deps, unit_ids, card_ids = technique_env(tmp_path)
    tdeps = technique_deps(deps, cards, cards_index)
    card_id = card_ids["category-theory.pdf"]
    card = cards.get(card_id)
    assert card is not None
    techniques = json.loads(card["techniques_json"])
    document_text = card_document(techniques, str(card["summary"]))

    # Legacy (pre-S03) index state: text already correct, metadata missing identity.
    cards_index.upsert(
        [(card_id, document_text, {"taxonomy_version": str(card["taxonomy_version"])})]
    )
    assert cards_index.documents()[card_id] == document_text

    dry_run = scope_resync_report(deps=tdeps)
    assert dry_run.updated == 1

    report = sync_technique_index(deps=tdeps)
    assert report.updated == 1
    _, metadata = cards_index.records()[card_id]
    assert metadata["paper_id"] == str(
        deps.proof_units.get(unit_ids["category-theory.pdf"])["paper_id"]
    )  # noqa: E501
    assert "source_document_id" in metadata

    second = sync_technique_index(deps=tdeps)
    assert (second.added, second.updated, second.removed) == (0, 0, 0)


@pytest.mark.security_regression
def test_statement_with_dangling_source_document_id_produces_zero_candidates(
    tmp_path: Path,
) -> None:
    units, index, deps, papers, unit_ids = statement_env(tmp_path)
    conn = deps.conn
    bad_unit_id = "pu-dangling0000001"
    job_id = conn.execute("SELECT id FROM jobs LIMIT 1").fetchone()["id"]
    # Simulates legacy/corrupt data (a dangling source_document_id that no longer resolves);
    # foreign_keys is briefly relaxed only to construct this otherwise-unreachable row.
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute(
        "INSERT INTO proof_units (id, source_document_id, paper_id, statement_text, "
        "proof_text, char_start, char_end, statement_char_start, statement_char_end, "
        "proof_char_start, proof_char_end, statement_kind, parser_version, status, job_id) "
        "VALUES (?, 'no-such-source-document', 'ghost-paper', 'S.', 'P.', 0, 10, 0, 5, 5, 10, "
        "'other', 'v0', 'validated', ?)",
        (bad_unit_id, job_id),
    )
    conn.commit()
    conn.execute("PRAGMA foreign_keys=ON")

    report = sync_statement_index(deps=deps)
    assert bad_unit_id not in index.documents()
    assert report.total == 0  # the dangling unit is quarantined, not indexed


@pytest.mark.security_regression
def test_statement_with_paper_id_mismatching_its_source_document_produces_zero_candidates(
    tmp_path: Path,
) -> None:
    """Legacy/corrupt denormalization: proof_units.paper_id disagrees with the paper_id of the
    row its own source_document_id actually points to. Quarantined, never indexed (ADR-042)."""
    units, index, deps, papers, unit_ids = statement_env(tmp_path)
    conn = deps.conn
    real_source_doc = conn.execute("SELECT id FROM source_documents LIMIT 1").fetchone()["id"]
    bad_unit_id = "pu-mismatch00000001"
    job_id = conn.execute("SELECT id FROM jobs LIMIT 1").fetchone()["id"]
    conn.execute(
        "INSERT INTO proof_units (id, source_document_id, paper_id, statement_text, "
        "proof_text, char_start, char_end, statement_char_start, statement_char_end, "
        "proof_char_start, proof_char_end, statement_kind, parser_version, status, job_id) "
        "VALUES (?, ?, 'wrong-paper-id', 'S.', 'P.', 20, 40, 20, 30, 30, 40, "
        "'other', 'v0', 'validated', ?)",
        (bad_unit_id, real_source_doc, job_id),
    )
    conn.commit()

    report = scope_resync_report(
        deps=SyncDeps(
            conn=deps.conn,
            store=deps.store,
            proof_units=deps.proof_units,
            cards=TechniqueCardsRepo(deps.conn),
            statements_index=deps.statements_index,
            cards_index=EmbeddingIndex(
                tmp_path / "cards-scan", DeterministicHashEmbedder(), TECHNIQUE_CARDS_COLLECTION
            ),
            source_documents=deps.source_documents,
        )
    )
    quarantined_ids = {c.id for c in report.candidates if c.action == "quarantine"}
    assert bad_unit_id in quarantined_ids


@pytest.mark.security_regression
def test_resync_does_not_re_embed_the_main_paper_corpus(tmp_path: Path) -> None:
    units, cards, cards_index, deps, unit_ids, _ = technique_env(tmp_path)
    tdeps = technique_deps(deps, cards, cards_index)

    # The main VectorStore's embedder is a spy; resync must never call it — S03 reuses the
    # paper_id metadata the chunks already carry from ingestion instead of re-embedding papers.
    corpus_embedder = _CountingEmbedder(DeterministicHashEmbedder())
    spied_store = VectorStore(tmp_path / "spied-chunks", corpus_embedder)  # type: ignore[arg-type]
    spied_deps = SyncDeps(
        conn=tdeps.conn,
        store=spied_store,
        proof_units=tdeps.proof_units,
        cards=tdeps.cards,
        statements_index=tdeps.statements_index,
        cards_index=tdeps.cards_index,
        source_documents=tdeps.source_documents,
    )
    resync_derived_indexes(deps=spied_deps)
    assert corpus_embedder.embed_documents_calls == 0


@pytest.mark.security_regression
def test_cross_scope_resync_canary_zero_leakage_between_collections(tmp_path: Path) -> None:
    """Two collections, same paper_id, different statement text: resync must never let one
    collection's proof-unit text end up attributed to the other's identity metadata."""
    from paper_rag.collection_scope import resolve_collection_scope

    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
providers:
  fake: {type: openai-compatible, base_url: http://example.invalid, requires_api_key: false}
models:
  fake/model: {provider: fake, retention_class: local-only}
tasks:
  evaluation: {fallback_disabled: true}
collections:
  collection-b: {}
"""
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "canary.sqlite3")
    database.migrate()
    conn = database.connect()
    ids = ensure_bootstrap(conn, config)
    documents = SourceDocumentsRepo(conn)
    jobs = JobsRepo(conn)
    units = ProofUnitsRepo(conn)

    collection_a = ids["default_collection_id"]
    collection_b = conn.execute(
        "SELECT id FROM collections WHERE project_id=? AND name='collection-b'",
        (ids["project_id"],),
    ).fetchone()["id"]

    doc_a = documents.upsert(
        collection_id=collection_a, external_id="dup", title="A title", content_hash="a" * 64
    )
    doc_b = documents.upsert(
        collection_id=collection_b, external_id="dup", title="B title", content_hash="b" * 64
    )
    job_id, _ = jobs.get_or_create(
        project_id=ids["project_id"],
        task_name="segmentation",
        idempotency_key="canary",
        requested_model_id="fake/model",
        prompt_version="seg_v1",
        config_hash=config.config_hash,
        input_content_hash="x" * 64,
    )
    unit_a = "pu-canary-a0000001"
    unit_b = "pu-canary-b0000001"
    units.add_proposed(
        unit_id=unit_a,
        source_document_id=doc_a,
        paper_id="dup",
        statement_text="Collection A secret statement.",
        proof_text="P.",
        char_start=0,
        char_end=10,
        statement_char_start=0,
        statement_char_end=5,
        proof_char_start=5,
        proof_char_end=10,
        statement_kind="other",
        parser_version=PARSER_VERSION,
        job_id=job_id,
    )
    # Same paper_id, disjoint char range: proof_units has no collection_id of its own, so two
    # units for the "same" paper_id in different collections must occupy different char spans
    # (UNIQUE(paper_id, char_start, char_end, parser_version)) -- this is exactly the kind of
    # cross-scope ambiguity ADR-042 exists to resolve one layer up, at CollectionScope.
    units.add_proposed(
        unit_id=unit_b,
        source_document_id=doc_b,
        paper_id="dup",
        statement_text="Collection B different statement.",
        proof_text="P.",
        char_start=20,
        char_end=30,
        statement_char_start=20,
        statement_char_end=25,
        proof_char_start=25,
        proof_char_end=30,
        statement_kind="other",
        parser_version=PARSER_VERSION,
        job_id=job_id,
    )
    units.set_review(unit_a, status="validated", review_metadata={})
    units.set_review(unit_b, status="validated", review_metadata={})

    statements_index = EmbeddingIndex(
        tmp_path / "canary-chroma", DeterministicHashEmbedder(), STATEMENTS_COLLECTION
    )
    deps = SyncDeps(
        conn=conn,
        store=VectorStore(tmp_path / "canary-chunks", DeterministicHashEmbedder()),
        proof_units=units,
        cards=TechniqueCardsRepo(conn),
        statements_index=statements_index,
        cards_index=EmbeddingIndex(
            tmp_path / "canary-cards", DeterministicHashEmbedder(), TECHNIQUE_CARDS_COLLECTION
        ),
        source_documents=documents,
    )
    resync_derived_indexes(deps=deps)

    docs = statements_index.documents()
    assert docs[unit_a] == "Collection A secret statement."
    assert docs[unit_b] == "Collection B different statement."
    assert docs[unit_a] != docs[unit_b]

    # [P1] The text-only canary above cannot see a metadata leak: prove each unit's stored
    # source_document_id/paper_id resolves to its own collection's source_documents row, not
    # the other collection's, even though both share paper_id "dup".
    records = statements_index.records()
    _, meta_a = records[unit_a]
    _, meta_b = records[unit_b]
    assert meta_a["source_document_id"] == doc_a
    assert meta_b["source_document_id"] == doc_b
    assert meta_a["source_document_id"] != meta_b["source_document_id"]
    assert meta_a["paper_id"] == meta_b["paper_id"] == "dup"

    scope_a = resolve_collection_scope(
        conn, project_id=ids["project_id"], collection_id=collection_a
    )
    scope_b = resolve_collection_scope(
        conn, project_id=ids["project_id"], collection_id=collection_b
    )
    assert scope_a.allowed_paper_ids == frozenset({"dup"})
    assert scope_b.allowed_paper_ids == frozenset({"dup"})
    # Each scope's own membership is correct; the derived-index text and metadata canaries
    # above prove neither the statement text nor the source_document_id ever crossed between
    # the two collections' proof units.
