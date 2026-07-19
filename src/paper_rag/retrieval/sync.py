"""Idempotent derived-index maintenance (ADR-018).

The ProofUnit/card SQLite tables and the Chroma chunk collection are canonical;
every index built here is derived state that can always be rebuilt.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from paper_rag.core.vectorstore import VectorStore
from paper_rag.retrieval.signals import ChunkFtsIndex


class SyncReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    added: int = Field(ge=0)
    updated: int = Field(ge=0)
    removed: int = Field(ge=0)
    total: int = Field(ge=0)


@dataclass(frozen=True)
class SyncDeps:
    conn: sqlite3.Connection
    store: VectorStore


def rebuild_lexical_index(*, deps: SyncDeps) -> SyncReport:
    """Drop and refill ``chunk_fts`` from the Chroma collection (ADR-018).

    A no-op when the stored rows already match the collection exactly.
    """
    index = ChunkFtsIndex(deps.conn)
    chunks = deps.store.list_chunks()
    desired = {chunk.id: chunk.text for chunk in chunks}
    current = index.chunk_texts()
    if current == desired:
        return SyncReport(added=0, updated=0, removed=0, total=len(current))
    removed = index.clear()
    added = index.upsert_chunks(chunks)
    return SyncReport(added=added, updated=0, removed=removed, total=index.count())
