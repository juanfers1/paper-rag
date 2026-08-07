"""Idempotent derived-index maintenance (ADR-018), scoped with paper/source identity (ADR-042).

The ProofUnit/card SQLite tables and the Chroma chunk collection are canonical;
every index built here is derived state that can always be rebuilt.

S03 adds ``source_document_id`` (statements) and ``paper_id`` + ``source_document_id``
(technique cards) to the upserted metadata, and quarantines — emits zero candidates for,
never indexes with unresolved/blank identity — any unit or card whose paper/source identity
does not resolve against canonical ``source_documents`` rows. ``scope_resync_report`` and
``resync_derived_indexes`` classify every candidate (add/update/remove/quarantine) before
(dry run) or while (apply) writing; both are idempotent by construction because every write is
an upsert/delete keyed by a stable id computed from a pure read of canonical state, so an
interrupted run can simply be re-invoked (see docs/plans/hardening-s03-collection-scope.md).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from paper_rag.core.vectorstore import VectorStore
from paper_rag.db.repos import ProofUnitsRepo, SourceDocumentsRepo, TechniqueCardsRepo
from paper_rag.retrieval.signals import (
    ChunkFtsIndex,
    EmbeddingIndex,
    card_document,
)

CandidateAction = Literal["add", "update", "remove", "quarantine"]


class SyncReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    added: int = Field(ge=0)
    updated: int = Field(ge=0)
    removed: int = Field(ge=0)
    total: int = Field(ge=0)


class ScopeCandidate(BaseModel):
    """One derived-index candidate's resync classification (S03 dry-run compatibility report)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    action: CandidateAction
    reason: str | None = None


class ScopeResyncReport(BaseModel):
    """Combined statements + technique_cards_idx resync classification (S03 merge gate)."""

    model_config = ConfigDict(extra="forbid")

    added: int = Field(ge=0)
    updated: int = Field(ge=0)
    removed: int = Field(ge=0)
    quarantined: int = Field(ge=0)
    total: int = Field(ge=0)
    candidates: list[ScopeCandidate] = Field(default_factory=list)


@dataclass(frozen=True)
class SyncDeps:
    conn: sqlite3.Connection
    store: VectorStore
    proof_units: ProofUnitsRepo | None = None
    cards: TechniqueCardsRepo | None = None
    statements_index: EmbeddingIndex | None = None
    cards_index: EmbeddingIndex | None = None
    source_documents: SourceDocumentsRepo | None = None


def rebuild_lexical_index(*, deps: SyncDeps) -> SyncReport:
    """Drop and refill ``chunk_fts`` from the Chroma collection (ADR-018).

    A no-op when the stored rows already match the collection exactly. Reads the main
    VectorStore's already-embedded chunks (``paper_id`` metadata set at ingestion); never calls
    ``store.add_chunks`` and so never re-embeds the paper corpus.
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


def _require_statement_deps(deps: SyncDeps) -> None:
    if deps.proof_units is None or deps.statements_index is None or deps.source_documents is None:
        raise ValueError(
            "statement-index sync requires proof_units, statements_index, and source_documents deps"
        )


def _require_technique_deps(deps: SyncDeps) -> None:
    if (
        deps.cards is None
        or deps.cards_index is None
        or deps.proof_units is None
        or deps.source_documents is None
    ):
        raise ValueError(
            "technique-index sync requires cards, cards_index, proof_units, and "
            "source_documents deps"
        )


def _statement_candidates(
    deps: SyncDeps,
) -> tuple[dict[str, tuple[str, dict[str, object]]], list[ScopeCandidate]]:
    """Desired ``statements`` documents plus quarantine records, from canonical SQLite.

    A unit is quarantined (zero candidate, never indexed with unresolved identity) when its
    ``source_document_id`` does not resolve to a real ``source_documents`` row, or when that
    row's ``external_id`` does not match the unit's own (denormalized) ``paper_id`` — legacy/
    corrupt data is never treated as globally valid (ADR-042).
    """
    assert deps.proof_units is not None
    assert deps.source_documents is not None
    desired: dict[str, tuple[str, dict[str, object]]] = {}
    quarantined: list[ScopeCandidate] = []
    for unit in deps.proof_units.list_by_status("validated"):
        unit_id = str(unit["id"])
        source_document_id = str(unit["source_document_id"])
        paper_id = str(unit["paper_id"])
        source_row = deps.source_documents.get_by_id(source_document_id)
        if source_row is None:
            quarantined.append(
                ScopeCandidate(
                    id=unit_id,
                    action="quarantine",
                    reason="source_document_id does not resolve to a source_documents row",
                )
            )
            continue
        if str(source_row["external_id"]) != paper_id:
            quarantined.append(
                ScopeCandidate(
                    id=unit_id,
                    action="quarantine",
                    reason="paper_id does not match the referenced source_document's external_id",
                )
            )
            continue
        desired[unit_id] = (
            str(unit["statement_text"]),
            {
                "paper_id": paper_id,
                "source_document_id": source_document_id,
                "parser_version": str(unit["parser_version"]),
                "char_start": int(unit["char_start"]),
                "char_end": int(unit["char_end"]),
            },
        )
    return desired, quarantined


def _technique_candidates(
    deps: SyncDeps,
) -> tuple[dict[str, tuple[str, dict[str, object]]], list[ScopeCandidate]]:
    """Desired ``technique_cards_idx`` documents plus quarantine records.

    A card is quarantined when its owning proof unit is missing, or when that unit's own
    paper/source identity does not resolve (same rule as ``_statement_candidates``) — a card
    never carries identity metadata the underlying unit itself could not establish.
    """
    assert deps.cards is not None
    assert deps.proof_units is not None
    assert deps.source_documents is not None
    desired: dict[str, tuple[str, dict[str, object]]] = {}
    quarantined: list[ScopeCandidate] = []
    for card in deps.cards.list_all():
        card_id = str(card["id"])
        unit = deps.proof_units.get(str(card["proof_unit_id"]))
        if unit is None:
            quarantined.append(
                ScopeCandidate(id=card_id, action="quarantine", reason="owning proof unit missing")
            )
            continue
        source_document_id = str(unit["source_document_id"])
        paper_id = str(unit["paper_id"])
        source_row = deps.source_documents.get_by_id(source_document_id)
        if source_row is None or str(source_row["external_id"]) != paper_id:
            quarantined.append(
                ScopeCandidate(
                    id=card_id,
                    action="quarantine",
                    reason="owning unit's paper/source identity does not resolve",
                )
            )
            continue
        techniques = [str(item) for item in json.loads(card["techniques_json"])]
        desired[card_id] = (
            card_document(techniques, str(card["summary"])),
            {
                "proof_unit_id": str(card["proof_unit_id"]),
                "taxonomy_version": str(card["taxonomy_version"]),
                "paper_id": paper_id,
                "source_document_id": source_document_id,
            },
        )
    return desired, quarantined


def _classify(
    index: EmbeddingIndex,
    desired: dict[str, tuple[str, dict[str, object]]],
    quarantined: list[ScopeCandidate],
    *,
    apply: bool,
) -> tuple[SyncReport, list[ScopeCandidate]]:
    """Diff ``desired`` against the index's current (document, metadata) records; apply iff
    ``apply``.

    Used for both the dry-run report (``apply=False``, no writes) and the real resync
    (``apply=True``) so the two can never disagree about what "would happen". Compares full
    records, not just document text (S03): a legacy entry whose text is unchanged but whose
    metadata is missing the new ``source_document_id``/``paper_id`` identity fields must be
    classified as an update, not silently treated as already-current.
    """
    current = index.records()
    to_remove = sorted(set(current) - set(desired))
    to_upsert: list[tuple[str, str, dict[str, object]]] = []
    candidates: list[ScopeCandidate] = list(quarantined)
    updated = 0
    for candidate_id, (document, metadata) in sorted(desired.items()):
        if candidate_id not in current:
            to_upsert.append((candidate_id, document, metadata))
            candidates.append(ScopeCandidate(id=candidate_id, action="add"))
        elif current[candidate_id] != (document, metadata):
            updated += 1
            to_upsert.append((candidate_id, document, metadata))
            candidates.append(ScopeCandidate(id=candidate_id, action="update"))
    for candidate_id in to_remove:
        candidates.append(ScopeCandidate(id=candidate_id, action="remove"))
    if apply:
        index.upsert(to_upsert)
        removed = index.delete(to_remove)
    else:
        removed = len(to_remove)
    added = len(to_upsert) - updated
    report = SyncReport(added=added, updated=updated, removed=removed, total=len(desired))
    return report, candidates


def sync_statement_index(*, deps: SyncDeps) -> SyncReport:
    """Mirror validated ProofUnit statements into the ``statements`` collection.

    Upsert-by-id for current validated units with resolvable paper/source identity,
    delete-by-id for entries whose unit is no longer validated (or was quarantined). A no-op
    on an unchanged second run (ADR-018), and reuses the existing ``paper_id`` already carried
    by ``proof_units`` — no re-embedding of the paper corpus.
    """
    _require_statement_deps(deps)
    assert deps.statements_index is not None
    desired, quarantined = _statement_candidates(deps)
    report, _candidates = _classify(deps.statements_index, desired, quarantined, apply=True)
    return report


def sync_technique_index(*, deps: SyncDeps) -> SyncReport:
    """Mirror technique cards into the ``technique_cards_idx`` collection.

    The embedded document is the card's ``techniques`` + ``summary`` (ADR-018), now carrying
    ``paper_id``/``source_document_id`` resolved through the owning proof unit. Upsert-by-id for
    current cards with resolvable identity, delete-by-id for cards that no longer exist.
    A no-op on an unchanged second run.
    """
    _require_technique_deps(deps)
    assert deps.cards_index is not None
    desired, quarantined = _technique_candidates(deps)
    report, _candidates = _classify(deps.cards_index, desired, quarantined, apply=True)
    return report


def _combine(
    statements: SyncReport,
    technique: SyncReport,
    candidates: list[ScopeCandidate],
) -> ScopeResyncReport:
    quarantined = sum(1 for candidate in candidates if candidate.action == "quarantine")
    return ScopeResyncReport(
        added=statements.added + technique.added,
        updated=statements.updated + technique.updated,
        removed=statements.removed + technique.removed,
        quarantined=quarantined,
        total=statements.total + technique.total,
        candidates=candidates,
    )


def scope_resync_report(*, deps: SyncDeps) -> ScopeResyncReport:
    """Dry-run compatibility report: classify every candidate without writing anything.

    Required before ``resync_derived_indexes`` (S03 merge gate: "dry-run compatibility report
    before resync"). Safe to call at any time; never mutates ``statements``/
    ``technique_cards_idx`` or SQLite.
    """
    _require_statement_deps(deps)
    _require_technique_deps(deps)
    assert deps.statements_index is not None
    assert deps.cards_index is not None
    stmt_desired, stmt_quarantined = _statement_candidates(deps)
    stmt_report, stmt_candidates = _classify(
        deps.statements_index, stmt_desired, stmt_quarantined, apply=False
    )
    tech_desired, tech_quarantined = _technique_candidates(deps)
    tech_report, tech_candidates = _classify(
        deps.cards_index, tech_desired, tech_quarantined, apply=False
    )
    return _combine(stmt_report, tech_report, stmt_candidates + tech_candidates)


def resync_derived_indexes(*, deps: SyncDeps) -> ScopeResyncReport:
    """Idempotent, resumable resync of both derived indexes with paper/source identity.

    Reuses the same per-id ``upsert``/``delete`` calls as ``sync_statement_index``/
    ``sync_technique_index`` (both keyed by stable id, both idempotent), so a second identical
    run reports an all-zero diff, and a run interrupted partway through (process killed, a
    single write raising) can simply be re-invoked: the desired-state computation is a pure
    read of canonical SQLite + current index state, so it recomputes exactly what is still
    outstanding rather than depending on a separate checkpoint that could drift from reality.
    """
    _require_statement_deps(deps)
    _require_technique_deps(deps)
    assert deps.statements_index is not None
    assert deps.cards_index is not None
    stmt_desired, stmt_quarantined = _statement_candidates(deps)
    stmt_report, stmt_candidates = _classify(
        deps.statements_index, stmt_desired, stmt_quarantined, apply=True
    )
    tech_desired, tech_quarantined = _technique_candidates(deps)
    tech_report, tech_candidates = _classify(
        deps.cards_index, tech_desired, tech_quarantined, apply=True
    )
    return _combine(stmt_report, tech_report, stmt_candidates + tech_candidates)
