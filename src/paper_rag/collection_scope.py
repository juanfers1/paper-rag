"""CollectionScope — collection identity as a data-plane invariant (ADR-042, card S03).

``resolve_collection_scope`` is the single fail-closed entry point for turning a caller-supplied
``project_id`` + collection selector into an authoritative ``CollectionScope``. It never falls
back to ``None``, ``"default"``, or any other implicit identity — see ADR-042 for the two latent
cross-scope bugs (``CollectionsRepo.get_by_name``, ``SourceDocumentsRepo.get_by_external_id``)
this module exists to route around, without modifying either.

This module applies no retrieval filter (that is S04): it only resolves identity and hydrates
canonical citation metadata.
"""

from __future__ import annotations

import json
import sqlite3

from pydantic import BaseModel, ConfigDict

from paper_rag.db.repos import CollectionsRepo, SourceDocumentsRepo
from paper_rag.errors import CollectionScopeError


class CollectionScope(BaseModel):
    """One resolved, fail-closed project+collection identity (ADR-042).

    ``allowed_paper_ids`` is the exact membership set — ``source_documents.external_id`` for this
    ``(project_id, collection_id)`` pair, nothing inferred or defaulted. A ``source_document_id``
    a candidate carries is provenance only; it never substitutes for resolving a scope here.

    Policy fields are ``tuple``/``frozenset``, not ``list``, so the resolved authorization
    object is immutable all the way down: ``model_config(frozen=True)`` alone only blocks
    reassigning a field, it does not stop a caller from mutating a mutable value already stored
    in one (e.g. ``scope.allowed_models.append(...)`` on a ``list`` field would silently widen
    the in-memory authorization after resolution).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    project_id: str
    collection_id: str
    collection_name: str
    allowed_models: tuple[str, ...] | None
    allowed_retention_classes: tuple[str, ...] | None
    allowed_paper_ids: frozenset[str]

    def allows_paper(self, paper_id: str) -> bool:
        return paper_id in self.allowed_paper_ids


class HydratedSource(BaseModel):
    """Citation metadata read from exactly one canonical ``source_documents`` row (ADR-042)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    paper_id: str
    title: str
    authors: list[str]
    source_path: str | None


def resolve_collection_scope(
    conn: sqlite3.Connection,
    *,
    project_id: str | None,
    collection_id: str | None = None,
    collection_name: str | None = None,
) -> CollectionScope:
    """Resolve one fail-closed ``CollectionScope`` or raise ``CollectionScopeError``.

    Fail-closed rules (ADR-042):

    - ``project_id`` is required; ``None``/empty raises. There is no implicit/default project.
    - Exactly one of ``collection_id`` / ``collection_name`` must be given; neither, or both,
      raises. There is no ``None``-means-"the configured default collection" bypass — the literal
      collection named ``"default"`` is resolved through the same narrow, project-scoped lookup
      as any other name and carries no special authorization meaning at this layer.
    - A ``collection_id`` that exists but belongs to a *different* project than ``project_id``
      fails exactly like an unknown id; the error never distinguishes the two cases.
    - Collection membership is resolved with narrow, project/collection-scoped repository
      queries only (``CollectionsRepo.get_by_id``/``get_by_project_and_name``,
      ``SourceDocumentsRepo.list_external_ids_for_collection``) — never the existing unscoped
      ``CollectionsRepo.get_by_name``.
    """
    if not project_id:
        raise CollectionScopeError("collection scope requires an explicit, non-empty project_id")

    have_id = bool(collection_id)
    have_name = bool(collection_name)
    if have_id == have_name:
        if have_id:
            raise CollectionScopeError(
                "collection scope accepts only one of collection_id or collection_name, not both"
            )
        raise CollectionScopeError(
            "collection scope requires exactly one of collection_id or collection_name"
        )

    collections = CollectionsRepo(conn)
    if collection_id:
        row = collections.get_by_id(collection_id)
        if row is None or str(row["project_id"]) != project_id:
            raise CollectionScopeError(
                f"no collection {collection_id!r} resolves for project {project_id!r}"
            )
    else:
        assert collection_name is not None  # narrowed by have_id == have_name above
        row = collections.get_by_project_and_name(project_id, collection_name)
        if row is None:
            raise CollectionScopeError(
                f"no collection named {collection_name!r} resolves for project {project_id!r}"
            )

    resolved_collection_id = str(row["id"])
    allowed_paper_ids = SourceDocumentsRepo(conn).list_external_ids_for_collection(
        resolved_collection_id
    )
    allowed_models_json = row["allowed_models_json"]
    allowed_retention_json = row["allowed_retention_classes_json"]
    return CollectionScope(
        project_id=project_id,
        collection_id=resolved_collection_id,
        collection_name=str(row["name"]),
        allowed_models=(
            tuple(json.loads(allowed_models_json)) if allowed_models_json is not None else None
        ),
        allowed_retention_classes=(
            tuple(json.loads(allowed_retention_json))
            if allowed_retention_json is not None
            else None
        ),
        allowed_paper_ids=allowed_paper_ids,
    )


def hydrate_source(
    conn: sqlite3.Connection,
    scope: CollectionScope,
    paper_id: str,
) -> HydratedSource | None:
    """Canonical citation metadata for ``paper_id`` within ``scope``, or ``None``.

    Reads only ``SourceDocumentsRepo.get_by_collection_and_external_id`` — the row scoped to
    ``scope.collection_id`` — never shared Chroma/FTS chunk metadata (``title``/``authors``/
    ``source_path`` cached there at ingestion are documented non-authoritative display data,
    ADR-042) and never the unscoped ``get_by_external_id``.
    """
    row = SourceDocumentsRepo(conn).get_by_collection_and_external_id(scope.collection_id, paper_id)
    if row is None:
        return None
    metadata = json.loads(row["metadata_json"] or "{}")
    authors_raw = metadata.get("authors") or []
    authors = [str(author) for author in authors_raw] if isinstance(authors_raw, list) else []
    source_path = metadata.get("source_path")
    return HydratedSource(
        paper_id=str(row["external_id"]),
        title=str(row["title"]),
        authors=authors,
        source_path=str(source_path) if source_path else None,
    )
