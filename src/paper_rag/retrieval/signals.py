"""Retrieval signals (ADR-018): named, local, deterministic rankers.

Signals are local-only — no provider client anywhere under ``retrieval/`` — and
degrade to empty ranklists when their data source is empty; they never fail
the query.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast

import chromadb
from pydantic import BaseModel, ConfigDict, Field

from paper_rag.collection_scope import CollectionScope
from paper_rag.db.repos import ProofUnitsRepo, TechniqueCardsRepo
from paper_rag.storage import ensure_private_dir

if TYPE_CHECKING:
    from paper_rag.core.embeddings import Embedder
    from paper_rag.core.models import Chunk

SignalName = Literal["statement", "technique", "lexical"]

#: Derived Chroma collection names (ADR-018); SQLite stays canonical and every
#: collection is rebuildable from it.
STATEMENTS_COLLECTION = "statements"
TECHNIQUE_CARDS_COLLECTION = "technique_cards_idx"


class SignalHit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signal: SignalName
    rank: int = Field(ge=1)  # 1-based within its signal
    score: float  # signal-native score, information only
    paper_id: str
    chunk_id: str | None = None
    proof_id: str | None = None
    text: str
    start_index: int = Field(ge=0)
    parser_version: str


class RetrievalSignal(Protocol):
    name: str

    def retrieve(self, query: str, top_k: int, *, scope: CollectionScope) -> list[SignalHit]: ...


_WORD = re.compile(r"\w", re.UNICODE)


def escape_fts_query(query: str) -> str:
    """Quote user input so FTS5 syntax characters can never raise (ADR-018).

    Each whitespace-separated term containing at least one word character is
    double-quoted (embedded quotes doubled); punctuation-only terms tokenize
    to nothing and are dropped. An empty result means "no query".
    """
    terms = [term for term in query.split() if _WORD.search(term)]
    return " ".join('"' + term.replace('"', '""') + '"' for term in terms)


class ChunkFtsIndex:
    """Derived FTS5 index over chunks (migration 0004, ADR-018).

    Canonical chunk state lives in Chroma; every write here is delete-then-insert
    keyed by ``chunk_id`` so re-feeding the same chunks is a no-op by construction.
    """

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def upsert_chunks(self, chunks: list[Chunk]) -> int:
        if not chunks:
            return 0
        ids = [chunk.id for chunk in chunks]
        placeholders = ", ".join("?" for _ in ids)
        with self._conn:
            self._conn.execute(
                f"DELETE FROM chunk_fts WHERE chunk_id IN ({placeholders})",
                ids,
            )
            self._conn.executemany(
                "INSERT INTO chunk_fts (chunk_id, paper_id, chunk_index, start_index, "
                "parser_version, text) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        chunk.id,
                        chunk.paper_id,
                        chunk.chunk_index,
                        chunk.start_index,
                        chunk.parser_version,
                        chunk.text,
                    )
                    for chunk in chunks
                ],
            )
        return len(chunks)

    def clear(self) -> int:
        with self._conn:
            cur = self._conn.execute("DELETE FROM chunk_fts")
        return cur.rowcount

    def count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS n FROM chunk_fts").fetchone()
        return int(row["n"])

    def chunk_texts(self) -> dict[str, str]:
        return {
            str(row["chunk_id"]): str(row["text"])
            for row in self._conn.execute("SELECT chunk_id, text FROM chunk_fts")
        }

    def search(self, query: str, top_k: int, *, scope: CollectionScope) -> list[SignalHit]:
        """BM25 ranking over chunk text; escaped queries never raise."""
        if top_k < 1:
            raise ValueError("top_k must be >= 1")
        escaped = escape_fts_query(query)
        if not escaped or not scope.allowed_paper_ids:
            return []
        allowed = sorted(scope.allowed_paper_ids)
        placeholders = ", ".join("?" for _ in allowed)
        rows = self._conn.execute(
            "SELECT chunk_id, paper_id, chunk_index, start_index, parser_version, text, "
            "bm25(chunk_fts) AS bm25_score FROM chunk_fts WHERE chunk_fts MATCH ? "
            f"AND paper_id IN ({placeholders}) ORDER BY bm25(chunk_fts) LIMIT ?",
            (escaped, *allowed, top_k),
        ).fetchall()
        hits: list[SignalHit] = []
        for rank, row in enumerate(rows, start=1):
            if not scope.allows_paper(str(row["paper_id"])):
                continue
            hits.append(
                SignalHit(
                    signal="lexical",
                    rank=rank,
                    # bm25() is negative (better = more negative); expose higher-is-better.
                    score=-float(row["bm25_score"]),
                    paper_id=str(row["paper_id"]),
                    chunk_id=str(row["chunk_id"]),
                    text=str(row["text"]),
                    start_index=int(row["start_index"]),
                    parser_version=str(row["parser_version"]),
                )
            )
        return hits


class LexicalSignal:
    name = "lexical"

    def __init__(self, index: ChunkFtsIndex):
        self._index = index

    def retrieve(self, query: str, top_k: int, *, scope: CollectionScope) -> list[SignalHit]:
        return self._index.search(query, top_k, scope=scope)


class EmbeddingIndex:
    """One derived Chroma collection keyed by stable document ids (ADR-018).

    Used for the ``statements`` and ``technique_cards_idx`` collections: upserts
    and deletes are idempotent by id, so syncing from canonical SQLite state is a
    no-op on an unchanged second run.
    """

    def __init__(
        self,
        path: Path,
        embedder: Embedder,
        collection_name: str,
        *,
        private_parent: bool = True,
    ):
        ensure_private_dir(path, private_parent=private_parent)
        self._embedder = embedder
        self._client = chromadb.PersistentClient(path=str(path))
        self._collection = self._client.get_or_create_collection(
            name=collection_name,
            metadata={"hnsw:space": "cosine"},
        )

    def documents(self) -> dict[str, str]:
        result = self._collection.get(include=["documents"])
        ids = result.get("ids") or []
        documents = result.get("documents") or []
        return {
            str(doc_id): document or "" for doc_id, document in zip(ids, documents, strict=True)
        }

    def records(self) -> dict[str, tuple[str, dict[str, Any]]]:
        """Every stored (document text, metadata) pair, keyed by id (S03).

        Unlike ``documents()``, this also returns metadata, so a caller diffing desired vs.
        current state can detect a metadata-only change (e.g. an added identity field) on a
        document whose text is unchanged -- ``documents()`` alone cannot see that.
        """
        result = self._collection.get(include=["documents", "metadatas"])
        ids = result.get("ids") or []
        documents = result.get("documents") or []
        metadatas = result.get("metadatas") or []
        return {
            str(doc_id): (document or "", dict(metadata or {}))
            for doc_id, document, metadata in zip(ids, documents, metadatas, strict=True)
        }

    def upsert(self, items: list[tuple[str, str, dict[str, Any]]]) -> int:
        """(id, document, metadata) rows; Chroma upsert is idempotent by id."""
        if not items:
            return 0
        self._collection.upsert(
            ids=[doc_id for doc_id, _, _ in items],
            documents=[document for _, document, _ in items],
            embeddings=cast(
                Any,
                self._embedder.embed_documents([document for _, document, _ in items]),
            ),
            metadatas=[metadata for _, _, metadata in items],
        )
        return len(items)

    def delete(self, ids: list[str]) -> int:
        if not ids:
            return 0
        self._collection.delete(ids=ids)
        return len(ids)

    def query(self, text: str, top_k: int, *, scope: CollectionScope) -> list[tuple[str, float]]:
        """(id, cosine similarity) pairs, best first; empty index yields []."""
        count = self._collection.count()
        if count == 0 or not scope.allowed_paper_ids:
            return []
        result = self._collection.query(
            query_embeddings=cast(Any, [self._embedder.embed_query(text)]),
            n_results=min(top_k, count),
            where=cast(Any, {"paper_id": {"$in": sorted(scope.allowed_paper_ids)}}),
            include=["distances"],
        )
        ids = result["ids"][0]
        distances = (result.get("distances") or [[]])[0]
        return [
            (str(doc_id), 1.0 - float(distance))
            for doc_id, distance in zip(ids, distances, strict=True)
        ]


class StatementSignal:
    """Semantic retrieval over validated ProofUnit statements (ADR-018).

    The ProofUnit table is canonical: hits whose unit is missing or no longer
    ``validated`` in SQLite are dropped even if the derived index still holds them.
    """

    name = "statement"

    def __init__(self, index: EmbeddingIndex, proof_units: ProofUnitsRepo):
        self._index = index
        self._proof_units = proof_units

    def retrieve(self, query: str, top_k: int, *, scope: CollectionScope) -> list[SignalHit]:
        if top_k < 1:
            raise ValueError("top_k must be >= 1")
        kept: list[tuple[str, float, sqlite3.Row]] = []
        for unit_id, score in self._index.query(query, top_k, scope=scope):
            unit = self._proof_units.get(unit_id)
            if (
                unit is None
                or unit["status"] != "validated"
                or not scope.allows_paper(str(unit["paper_id"]))
            ):
                continue
            kept.append((unit_id, score, unit))
        return [
            SignalHit(
                signal="statement",
                rank=rank,
                score=score,
                paper_id=str(unit["paper_id"]),
                proof_id=unit_id,
                text=str(unit["statement_text"]),
                start_index=int(unit["char_start"]),
                parser_version=str(unit["parser_version"]),
            )
            for rank, (unit_id, score, unit) in enumerate(kept, start=1)
        ]


def card_document(techniques: list[str], summary: str) -> str:
    """The embedded text of a technique card: ``techniques`` + ``summary`` (ADR-018)."""
    return ", ".join(techniques) + "\n" + summary


class TechniqueSignal:
    """Semantic retrieval over technique cards; candidates are the cards' ProofUnits.

    Cards whose unit is missing or no longer ``validated`` in SQLite are dropped
    even if the derived index still holds them (canonical store wins).
    """

    name = "technique"

    def __init__(
        self,
        index: EmbeddingIndex,
        cards: TechniqueCardsRepo,
        proof_units: ProofUnitsRepo,
    ):
        self._index = index
        self._cards = cards
        self._proof_units = proof_units

    def retrieve(self, query: str, top_k: int, *, scope: CollectionScope) -> list[SignalHit]:
        if top_k < 1:
            raise ValueError("top_k must be >= 1")
        kept: list[tuple[str, float, sqlite3.Row, sqlite3.Row]] = []
        for card_id, score in self._index.query(query, top_k, scope=scope):
            card = self._cards.get(card_id)
            if card is None:
                continue
            unit = self._proof_units.get(str(card["proof_unit_id"]))
            if (
                unit is None
                or unit["status"] != "validated"
                or not scope.allows_paper(str(unit["paper_id"]))
            ):
                continue
            kept.append((card_id, score, card, unit))
        return [
            SignalHit(
                signal="technique",
                rank=rank,
                score=score,
                paper_id=str(unit["paper_id"]),
                proof_id=str(unit["id"]),
                text=card_document(
                    [str(item) for item in json.loads(card["techniques_json"])],
                    str(card["summary"]),
                ),
                start_index=int(unit["char_start"]),
                parser_version=str(unit["parser_version"]),
            )
            for rank, (_, score, card, unit) in enumerate(kept, start=1)
        ]
