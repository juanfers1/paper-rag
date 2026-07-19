"""Retrieval signals (ADR-018): named, local, deterministic rankers.

Signals are local-only — no provider client anywhere under ``retrieval/`` — and
degrade to empty ranklists when their data source is empty; they never fail
the query.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from paper_rag.core.models import Chunk

SignalName = Literal["statement", "technique", "lexical"]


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

    def retrieve(self, query: str, top_k: int) -> list[SignalHit]: ...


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

    def search(self, query: str, top_k: int) -> list[SignalHit]:
        """BM25 ranking over chunk text; escaped queries never raise."""
        if top_k < 1:
            raise ValueError("top_k must be >= 1")
        escaped = escape_fts_query(query)
        if not escaped:
            return []
        rows = self._conn.execute(
            "SELECT chunk_id, paper_id, chunk_index, start_index, parser_version, text, "
            "bm25(chunk_fts) AS bm25_score FROM chunk_fts WHERE chunk_fts MATCH ? "
            "ORDER BY bm25(chunk_fts) LIMIT ?",
            (escaped, top_k),
        ).fetchall()
        hits: list[SignalHit] = []
        for rank, row in enumerate(rows, start=1):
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

    def retrieve(self, query: str, top_k: int) -> list[SignalHit]:
        return self._index.search(query, top_k)
