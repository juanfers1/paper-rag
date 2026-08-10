"""ADR-037 visibility gate unit tests (F2).

The gate is a pair of pure functions over ``AppConfig`` + ``CollectionsRepo``. These tests
exercise the config-only listing (``visible_collections``) and the existence+visibility
check (``assert_collection_accessible``) without spinning up FastAPI.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from paper_rag.config import AppConfig, CollectionConfig
from paper_rag.db import CollectionsRepo, Database, ensure_bootstrap
from paper_rag.errors import ConfigError
from paper_rag.gui.access import assert_collection_accessible, visible_collections


def _config() -> AppConfig:
    return AppConfig.model_validate(
        {
            "providers": {
                "fake": {"type": "openai-compatible", "base_url": "http://localhost:1/v1"}
            },
            "models": {"fake/model": {"provider": "fake", "retention_class": "local-only"}},
            "tasks": {"ask": {"models": ["fake/model"]}},
            "collections": {
                "public-papers": {"visibility": "public"},
                "project-notes": {"visibility": "project"},
                "private-notes": {"visibility": "private"},
                "confidential-drafts": {"visibility": "private"},
            },
        }
    )


def _repo(tmp_path: Path, config: AppConfig) -> tuple[CollectionsRepo, str]:
    """Returns (repo, project_id) -- S07/ADR-043 requires project_id at every
    assert_collection_accessible call site."""
    database = Database(tmp_path / "test.sqlite3")
    database.migrate()
    connection = database.connect()
    ids = ensure_bootstrap(connection, config)
    return CollectionsRepo(connection), str(ids["project_id"])


def test_visible_collections_excludes_private_by_default() -> None:
    config = _config()
    assert visible_collections(config) == ["public-papers", "project-notes"]


def test_visible_collections_includes_private_when_opted_in() -> None:
    config = _config()
    assert visible_collections(config, include_private=True) == [
        "public-papers",
        "project-notes",
        "private-notes",
        "confidential-drafts",
    ]


def test_visible_collections_preserves_config_order() -> None:
    """The listing follows the config dict insertion order, not sorted or filtered-then-sorted."""
    config = _config()
    assert visible_collections(config) == ["public-papers", "project-notes"]
    assert visible_collections(config, include_private=True) == [
        "public-papers",
        "project-notes",
        "private-notes",
        "confidential-drafts",
    ]


def test_visible_collections_empty_config() -> None:
    config = AppConfig.model_validate(
        {
            "providers": {"fake": {"type": "openai-compatible"}},
            "models": {"fake/model": {"provider": "fake", "retention_class": "local-only"}},
            "tasks": {"ask": {"models": ["fake/model"]}},
        }
    )
    assert visible_collections(config) == []
    assert visible_collections(config, include_private=True) == []


def test_assert_collection_accessible_accepts_none(tmp_path: Path) -> None:
    """None (the configured default) is always accepted; the engine resolves it."""
    config = _config()
    repo, project_id = _repo(tmp_path, config)
    assert_collection_accessible(
        None, config=config, repo=repo, allow_private=False, project_id=project_id
    )
    assert_collection_accessible(
        None, config=config, repo=repo, allow_private=True, project_id=project_id
    )


def test_assert_collection_accessible_accepts_default_string(tmp_path: Path) -> None:
    config = _config()
    repo, project_id = _repo(tmp_path, config)
    assert_collection_accessible(
        "default", config=config, repo=repo, allow_private=False, project_id=project_id
    )


def test_assert_collection_accessible_accepts_public_without_opt_in(tmp_path: Path) -> None:
    config = _config()
    repo, project_id = _repo(tmp_path, config)
    assert_collection_accessible(
        "public-papers", config=config, repo=repo, allow_private=False, project_id=project_id
    )


def test_assert_collection_accessible_rejects_private_without_opt_in(tmp_path: Path) -> None:
    config = _config()
    repo, project_id = _repo(tmp_path, config)
    with pytest.raises(ConfigError, match="private.*explicit opt-in"):
        assert_collection_accessible(
            "private-notes", config=config, repo=repo, allow_private=False, project_id=project_id
        )


def test_assert_collection_accessible_accepts_private_with_opt_in(tmp_path: Path) -> None:
    config = _config()
    repo, project_id = _repo(tmp_path, config)
    assert_collection_accessible(
        "private-notes", config=config, repo=repo, allow_private=True, project_id=project_id
    )


def test_assert_collection_accessible_rejects_unknown_name(tmp_path: Path) -> None:
    config = _config()
    repo, project_id = _repo(tmp_path, config)
    with pytest.raises(ConfigError, match="unknown collection 'no-such-collection'"):
        assert_collection_accessible(
            "no-such-collection",
            config=config,
            repo=repo,
            allow_private=True,
            project_id=project_id,
        )


def test_assert_collection_accessible_accepts_project_without_opt_in(tmp_path: Path) -> None:
    """project visibility is listed but still queryable without opt-in (only private needs it)."""
    config = _config()
    repo, project_id = _repo(tmp_path, config)
    assert_collection_accessible(
        "project-notes", config=config, repo=repo, allow_private=False, project_id=project_id
    )


def test_collection_default_visibility_is_private() -> None:
    """Sanity: CollectionConfig.visibility defaults to 'private' (schema.py)."""
    assert CollectionConfig().visibility == "private"
