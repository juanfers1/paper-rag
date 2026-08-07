"""ADR-042 / card S03 — CollectionScope resolution and citation hydration.

Adversarial tests for the fail-closed invariants: scope resolution must distinguish projects
and collection memberships even when the same paper_id exists in multiple scopes; unknown,
missing, ambiguous, None, and implicit-default inputs must fail closed; citation metadata must
always come from the selected collection's canonical row, never a shared-index cache or another
collection's row.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError

from paper_rag.collection_scope import (
    CollectionScope,
    HydratedSource,
    hydrate_source,
    resolve_collection_scope,
)
from paper_rag.config import AppConfig
from paper_rag.db import CollectionsRepo, Database, ensure_bootstrap
from paper_rag.errors import CollectionScopeError

# Module-level marker: CollectionScope resolution is a required-CI security regression
# (roadmap security-regressions group covers "collection/evidence/HTTP/upload/permissions").
pytestmark = pytest.mark.security_regression

CFG = """
providers:
  local: {type: openai-compatible, base_url: http://localhost:8000/v1, requires_api_key: false}
models:
  local/llama: {provider: local, retention_class: local-only}
tasks:
  ask: {models: [local/llama]}
collections:
  shared-name:
    allowed_models: [local/llama]
    allowed_retention_classes: [local-only]
"""


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    p = tmp_path / "config.yaml"
    p.write_text(CFG)
    return AppConfig.load(p, env={})


@pytest.fixture
def db(tmp_path: Path) -> Database:
    d = Database(tmp_path / "t.sqlite3")
    d.migrate()
    return d


def _insert_project(conn: sqlite3.Connection, *, user_id: str, name: str) -> str:
    project_id = uuid.uuid4().hex
    with conn:
        conn.execute(
            "INSERT INTO projects (id, user_id, name) VALUES (?, ?, ?)",
            (project_id, user_id, name),
        )
    return project_id


def _insert_collection(
    conn: sqlite3.Connection,
    *,
    project_id: str,
    name: str,
    owner_user_id: str,
    allowed_models: list[str] | None = None,
    allowed_retention_classes: list[str] | None = None,
) -> str:
    collection_id = uuid.uuid4().hex
    with conn:
        conn.execute(
            "INSERT INTO collections (id, project_id, name, owner_user_id, visibility, "
            "allowed_models_json, allowed_retention_classes_json) "
            "VALUES (?, ?, ?, ?, 'private', ?, ?)",
            (
                collection_id,
                project_id,
                name,
                owner_user_id,
                json.dumps(allowed_models) if allowed_models else None,
                json.dumps(allowed_retention_classes) if allowed_retention_classes else None,
            ),
        )
    return collection_id


def _insert_source_document(
    conn: sqlite3.Connection,
    *,
    collection_id: str,
    external_id: str,
    title: str,
    authors: list[str] | None = None,
    source_path: str | None = None,
) -> str:
    doc_id = uuid.uuid4().hex
    metadata: dict[str, object] = {"authors": authors or []}
    if source_path is not None:
        metadata["source_path"] = source_path
    with conn:
        conn.execute(
            "INSERT INTO source_documents (id, collection_id, external_id, title, "
            "content_hash, metadata_json) VALUES (?, ?, ?, ?, ?, ?)",
            (doc_id, collection_id, external_id, title, "c" * 64, json.dumps(metadata)),
        )
    return doc_id


# --- 1. scope resolution distinguishes projects/collections sharing a name or paper_id -------


def test_two_projects_each_with_a_same_named_collection_resolve_independently(
    db: Database, config: AppConfig
) -> None:
    conn = db.connect()
    ids = ensure_bootstrap(conn, config)
    user_id = ids["user_id"]
    project_a = ids["project_id"]
    project_b = _insert_project(conn, user_id=user_id, name="second-project")
    collection_a = CollectionsRepo(conn).get_by_project_and_name(project_a, "shared-name")
    assert collection_a is not None
    collection_b_id = _insert_collection(
        conn, project_id=project_b, name="shared-name", owner_user_id=user_id
    )
    _insert_source_document(
        conn, collection_id=str(collection_a["id"]), external_id="paper-x", title="Project A copy"
    )
    _insert_source_document(
        conn, collection_id=collection_b_id, external_id="paper-y", title="Project B copy"
    )

    scope_a = resolve_collection_scope(conn, project_id=project_a, collection_name="shared-name")
    scope_b = resolve_collection_scope(conn, project_id=project_b, collection_name="shared-name")
    assert scope_a.collection_id != scope_b.collection_id
    assert scope_a.project_id == project_a
    assert scope_b.project_id == project_b
    assert scope_a.allowed_paper_ids == frozenset({"paper-x"})
    assert scope_b.allowed_paper_ids == frozenset({"paper-y"})


def test_same_paper_id_in_two_collections_stays_disjoint_in_each_scope(
    db: Database, config: AppConfig
) -> None:
    conn = db.connect()
    ids = ensure_bootstrap(conn, config)
    collection_a = ids["default_collection_id"]
    collection_b = _insert_collection(
        conn,
        project_id=ids["project_id"],
        name="second-collection",
        owner_user_id=ids["user_id"],
    )
    _insert_source_document(
        conn, collection_id=collection_a, external_id="dup-paper", title="A's title"
    )
    _insert_source_document(
        conn, collection_id=collection_b, external_id="dup-paper", title="B's title"
    )

    scope_a = resolve_collection_scope(
        conn, project_id=ids["project_id"], collection_id=collection_a
    )
    scope_b = resolve_collection_scope(
        conn, project_id=ids["project_id"], collection_id=collection_b
    )
    assert scope_a.allowed_paper_ids == frozenset({"dup-paper"})
    assert scope_b.allowed_paper_ids == frozenset({"dup-paper"})
    assert scope_a.collection_id != scope_b.collection_id


def test_resolved_scope_carries_configured_model_and_retention_policy(
    db: Database, config: AppConfig
) -> None:
    conn = db.connect()
    ids = ensure_bootstrap(conn, config)
    scope = resolve_collection_scope(
        conn, project_id=ids["project_id"], collection_name="shared-name"
    )
    assert scope.allowed_models == ("local/llama",)
    assert scope.allowed_retention_classes == ("local-only",)
    default_scope = resolve_collection_scope(
        conn, project_id=ids["project_id"], collection_name="default"
    )
    assert default_scope.allowed_models is None
    assert default_scope.allowed_retention_classes is None


# --- 2. citation hydration always comes from the selected collection's canonical row ----------


def test_hydrate_source_uses_the_selected_collections_row_not_the_other_collections(
    db: Database, config: AppConfig
) -> None:
    conn = db.connect()
    ids = ensure_bootstrap(conn, config)
    collection_a = ids["default_collection_id"]
    collection_b = _insert_collection(
        conn,
        project_id=ids["project_id"],
        name="second-collection",
        owner_user_id=ids["user_id"],
    )
    _insert_source_document(
        conn,
        collection_id=collection_a,
        external_id="dup-paper",
        title="A's title",
        authors=["Ada"],
        source_path="/papers/a.pdf",
    )
    _insert_source_document(
        conn,
        collection_id=collection_b,
        external_id="dup-paper",
        title="B's title",
        authors=["Bea"],
        source_path="/papers/b.pdf",
    )
    scope_a = resolve_collection_scope(
        conn, project_id=ids["project_id"], collection_id=collection_a
    )
    scope_b = resolve_collection_scope(
        conn, project_id=ids["project_id"], collection_id=collection_b
    )

    hydrated_a = hydrate_source(conn, scope_a, "dup-paper")
    hydrated_b = hydrate_source(conn, scope_b, "dup-paper")

    assert hydrated_a == HydratedSource(
        paper_id="dup-paper", title="A's title", authors=["Ada"], source_path="/papers/a.pdf"
    )
    assert hydrated_b == HydratedSource(
        paper_id="dup-paper", title="B's title", authors=["Bea"], source_path="/papers/b.pdf"
    )
    assert hydrated_a.title != hydrated_b.title
    assert hydrated_a.authors != hydrated_b.authors


def test_hydrate_source_returns_none_when_paper_not_in_selected_collection(
    db: Database, config: AppConfig
) -> None:
    conn = db.connect()
    ids = ensure_bootstrap(conn, config)
    other_collection = _insert_collection(
        conn,
        project_id=ids["project_id"],
        name="empty-collection",
        owner_user_id=ids["user_id"],
    )
    _insert_source_document(
        conn,
        collection_id=ids["default_collection_id"],
        external_id="only-in-default",
        title="T",
    )
    scope = resolve_collection_scope(
        conn, project_id=ids["project_id"], collection_id=other_collection
    )
    assert hydrate_source(conn, scope, "only-in-default") is None


# --- 3. unknown / missing / ambiguous / None / implicit-default all fail closed ---------------


def test_missing_or_empty_project_id_fails_closed(db: Database, config: AppConfig) -> None:
    conn = db.connect()
    ensure_bootstrap(conn, config)
    with pytest.raises(CollectionScopeError):
        resolve_collection_scope(conn, project_id=None, collection_name="default")
    with pytest.raises(CollectionScopeError):
        resolve_collection_scope(conn, project_id="", collection_name="default")


def test_unknown_project_id_fails_closed(db: Database, config: AppConfig) -> None:
    conn = db.connect()
    ensure_bootstrap(conn, config)
    with pytest.raises(CollectionScopeError):
        resolve_collection_scope(conn, project_id="ghost-project", collection_name="default")


def test_unknown_collection_selector_fails_closed(db: Database, config: AppConfig) -> None:
    conn = db.connect()
    ids = ensure_bootstrap(conn, config)
    with pytest.raises(CollectionScopeError):
        resolve_collection_scope(conn, project_id=ids["project_id"], collection_name="ghost")
    with pytest.raises(CollectionScopeError):
        resolve_collection_scope(conn, project_id=ids["project_id"], collection_id="ghost-id")


def test_neither_or_both_selectors_given_fails_closed(db: Database, config: AppConfig) -> None:
    conn = db.connect()
    ids = ensure_bootstrap(conn, config)
    with pytest.raises(CollectionScopeError):
        resolve_collection_scope(conn, project_id=ids["project_id"])
    with pytest.raises(CollectionScopeError):
        resolve_collection_scope(
            conn,
            project_id=ids["project_id"],
            collection_id=ids["default_collection_id"],
            collection_name="default",
        )


def test_collection_id_belonging_to_another_project_fails_closed_as_unknown(
    db: Database, config: AppConfig
) -> None:
    conn = db.connect()
    ids = ensure_bootstrap(conn, config)
    other_project = _insert_project(conn, user_id=ids["user_id"], name="other-project")
    with pytest.raises(CollectionScopeError):
        resolve_collection_scope(
            conn, project_id=other_project, collection_id=ids["default_collection_id"]
        )


def test_default_collection_name_is_not_a_magic_bypass(db: Database, config: AppConfig) -> None:
    """ "default" is resolved through the same narrow, project-scoped lookup as any other name;
    it grants no implicit project and is denied exactly like any other name without one."""
    conn = db.connect()
    ids = ensure_bootstrap(conn, config)
    with pytest.raises(CollectionScopeError):
        resolve_collection_scope(conn, project_id=None, collection_name="default")
    with pytest.raises(CollectionScopeError):
        resolve_collection_scope(conn, project_id="ghost-project", collection_name="default")
    # With a valid, explicit project_id it resolves like any other name — no special denial.
    scope = resolve_collection_scope(conn, project_id=ids["project_id"], collection_name="default")
    assert scope.collection_name == "default"


def test_ambiguous_name_across_projects_is_never_silently_resolved(
    db: Database, config: AppConfig
) -> None:
    """Demonstrates why resolve_collection_scope never calls the unscoped CollectionsRepo
    .get_by_name: two projects share a collection name, and that old method silently picks one
    of the two ambiguous rows, while the new resolver refuses to guess without a project_id."""
    conn = db.connect()
    ids = ensure_bootstrap(conn, config)
    other_project = _insert_project(conn, user_id=ids["user_id"], name="other-project")
    _insert_collection(
        conn, project_id=other_project, name="shared-name", owner_user_id=ids["user_id"]
    )

    ambiguous = CollectionsRepo(conn).get_by_name("shared-name")
    assert ambiguous is not None  # the old unscoped method masks the ambiguity

    with pytest.raises(CollectionScopeError):
        resolve_collection_scope(conn, project_id=None, collection_name="shared-name")


# --- CollectionScope itself -------------------------------------------------------------------


def test_collection_scope_allows_paper_membership_check() -> None:
    scope = CollectionScope(
        project_id="p1",
        collection_id="c1",
        collection_name="c",
        allowed_models=None,
        allowed_retention_classes=None,
        allowed_paper_ids=frozenset({"a", "b"}),
    )
    assert scope.allows_paper("a")
    assert not scope.allows_paper("z")


def test_collection_scope_is_frozen() -> None:
    scope = CollectionScope(
        project_id="p1",
        collection_id="c1",
        collection_name="c",
        allowed_models=None,
        allowed_retention_classes=None,
        allowed_paper_ids=frozenset(),
    )
    with pytest.raises(ValidationError):
        scope.project_id = "other"  # type: ignore[misc]


def test_collection_scope_policy_fields_are_deeply_immutable() -> None:
    """[P2] frozen=True alone only blocks field *reassignment*; a mutable list value stored in
    a field can still be mutated in place, silently widening a resolved scope in memory. Policy
    fields must be tuples so no in-place mutation is even possible (ADR-042)."""
    scope = CollectionScope(
        project_id="p1",
        collection_id="c1",
        collection_name="c",
        allowed_models=("local/llama",),
        allowed_retention_classes=("local-only",),
        allowed_paper_ids=frozenset({"a"}),
    )
    assert isinstance(scope.allowed_models, tuple)
    assert isinstance(scope.allowed_retention_classes, tuple)
    with pytest.raises(AttributeError):
        scope.allowed_models.append("remote/*")  # type: ignore[union-attr]
    with pytest.raises(AttributeError):
        scope.allowed_retention_classes.clear()  # type: ignore[union-attr]
    # Unaffected by the failed mutation attempts above.
    assert scope.allowed_models == ("local/llama",)
    assert scope.allowed_retention_classes == ("local-only",)


def test_collection_scope_coerces_list_input_to_tuple() -> None:
    """Callers passing plain lists (e.g. straight from ``json.loads``) still get a genuinely
    immutable resolved scope back -- pydantic coerces list input to the declared tuple type."""
    scope = CollectionScope(
        project_id="p1",
        collection_id="c1",
        collection_name="c",
        allowed_models=["local/llama", "local/other"],  # type: ignore[arg-type]
        allowed_retention_classes=None,
        allowed_paper_ids=frozenset(),
    )
    assert scope.allowed_models == ("local/llama", "local/other")
    assert isinstance(scope.allowed_models, tuple)
