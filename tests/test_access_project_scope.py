"""S07 — assert_collection_accessible must be project-scoped (ADR-043).

Pre-S07 it resolves collections via ``CollectionsRepo.get_by_name`` (no project
filter), the same unscoped-lookup class of bug S03/ADR-042 fixed for the data-plane
resolver. This mirrors that fix for the GUI's access gate: a required ``project_id``
keyword and ``get_by_project_and_name`` instead of ``get_by_name``. Guessing another
project's collection id/name must fail closed as "unknown collection", identical to
the existing unknown-name error path (no new information is leaked to the caller
about whether the name exists under a *different* project).

Red-first: ``project_id`` is not a parameter yet, so passing it is a ``TypeError``
against pre-fix code.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from paper_rag.config import AppConfig
from paper_rag.db import CollectionsRepo, Database, ensure_bootstrap
from paper_rag.errors import ConfigError
from paper_rag.gui.access import assert_collection_accessible

pytestmark = pytest.mark.security_regression


def _config() -> AppConfig:
    return AppConfig.model_validate(
        {
            "providers": {
                "fake": {"type": "openai-compatible", "base_url": "http://localhost:1/v1"}
            },
            "models": {"fake/model": {"provider": "fake", "retention_class": "local-only"}},
            "tasks": {"ask": {"models": ["fake/model"]}},
            "collections": {"public-papers": {"visibility": "public"}},
        }
    )


def test_assert_collection_accessible_requires_the_callers_own_project(
    tmp_path: Path,
) -> None:
    config = _config()
    database = Database(tmp_path / "t.sqlite3")
    database.migrate()
    conn = database.connect()
    ids = ensure_bootstrap(conn, config)
    repo = CollectionsRepo(conn)

    # The owning project resolves the collection normally.
    assert_collection_accessible(
        "public-papers",
        config=config,
        repo=repo,
        allow_private=False,
        project_id=str(ids["project_id"]),
    )


def test_assert_collection_accessible_fails_closed_for_a_guessed_foreign_project_id(
    tmp_path: Path,
) -> None:
    config = _config()
    database = Database(tmp_path / "t.sqlite3")
    database.migrate()
    conn = database.connect()
    ids = ensure_bootstrap(conn, config)
    repo = CollectionsRepo(conn)

    other_project_id = uuid.uuid4().hex
    with conn:
        conn.execute(
            "INSERT INTO projects (id, user_id, name) VALUES (?, ?, ?)",
            (other_project_id, ids["user_id"], "other-project"),
        )

    # A collection with the same *name* exists, but only under the real project;
    # a caller guessing/forging another project id must still be refused.
    with pytest.raises(ConfigError, match="unknown collection 'public-papers'"):
        assert_collection_accessible(
            "public-papers",
            config=config,
            repo=repo,
            allow_private=False,
            project_id=other_project_id,
        )
