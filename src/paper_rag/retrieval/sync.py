"""Idempotent derived-index maintenance (ADR-018).

The ProofUnit/card SQLite tables and the Chroma chunk collection are canonical;
every index built here is derived state that can always be rebuilt.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from paper_rag.core.vectorstore import VectorStore
from paper_rag.db.repos import ProofUnitsRepo, TechniqueCardsRepo
from paper_rag.retrieval.signals import (
    ChunkFtsIndex,
    EmbeddingIndex,
    card_document,
)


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
    proof_units: ProofUnitsRepo | None = None
    cards: TechniqueCardsRepo | None = None
    statements_index: EmbeddingIndex | None = None
    cards_index: EmbeddingIndex | None = None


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


def sync_statement_index(*, deps: SyncDeps) -> SyncReport:
    """Mirror validated ProofUnit statements into the ``statements`` collection.

    Upsert-by-id for current validated units, delete-by-id for entries whose
    unit is no longer validated (rejected units leave the index). A no-op on an
    unchanged second run (ADR-018).
    """
    if deps.proof_units is None or deps.statements_index is None:
        raise ValueError("sync_statement_index requires proof_units and statements_index deps")
    index = deps.statements_index
    desired: dict[str, tuple[str, dict[str, object]]] = {}
    for unit in deps.proof_units.list_by_status("validated"):
        desired[str(unit["id"])] = (
            str(unit["statement_text"]),
            {
                "paper_id": str(unit["paper_id"]),
                "parser_version": str(unit["parser_version"]),
                "char_start": int(unit["char_start"]),
                "char_end": int(unit["char_end"]),
            },
        )
    current = index.documents()
    to_remove = sorted(set(current) - set(desired))
    to_upsert: list[tuple[str, str, dict[str, object]]] = []
    updated = 0
    for unit_id, (document, metadata) in sorted(desired.items()):
        if unit_id not in current:
            to_upsert.append((unit_id, document, metadata))
        elif current[unit_id] != document:
            updated += 1
            to_upsert.append((unit_id, document, metadata))
    index.upsert(to_upsert)
    removed = index.delete(to_remove)
    added = len(to_upsert) - updated
    return SyncReport(added=added, updated=updated, removed=removed, total=len(desired))


def sync_technique_index(*, deps: SyncDeps) -> SyncReport:
    """Mirror technique cards into the ``technique_cards_idx`` collection.

    The embedded document is the card's ``techniques`` + ``summary`` (ADR-018).
    Upsert-by-id for current cards, delete-by-id for cards that no longer exist.
    A no-op on an unchanged second run.
    """
    if deps.cards is None or deps.cards_index is None:
        raise ValueError("sync_technique_index requires cards and cards_index deps")
    index = deps.cards_index
    desired: dict[str, tuple[str, dict[str, object]]] = {}
    for card in deps.cards.list_all():
        techniques = [str(item) for item in json.loads(card["techniques_json"])]
        desired[str(card["id"])] = (
            card_document(techniques, str(card["summary"])),
            {
                "proof_unit_id": str(card["proof_unit_id"]),
                "taxonomy_version": str(card["taxonomy_version"]),
            },
        )
    current = index.documents()
    to_remove = sorted(set(current) - set(desired))
    to_upsert: list[tuple[str, str, dict[str, object]]] = []
    updated = 0
    for card_id, (document, metadata) in sorted(desired.items()):
        if card_id not in current:
            to_upsert.append((card_id, document, metadata))
        elif current[card_id] != document:
            updated += 1
            to_upsert.append((card_id, document, metadata))
    index.upsert(to_upsert)
    removed = index.delete(to_remove)
    added = len(to_upsert) - updated
    return SyncReport(added=added, updated=updated, removed=removed, total=len(desired))
