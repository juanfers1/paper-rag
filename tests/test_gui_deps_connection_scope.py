"""S07 — GuiDeps must hand every caller an explicit, request-scoped connection.

Red-first: pre-S07, ``GuiDeps._connection()`` returns ``self.database.connect()`` (the
one process-lifetime singleton) and ``ask_deps`` / ``socratic_deps`` /
``formalization_deps`` / ``collections_repo`` all reach it implicitly. These tests
target the new API (``request_connection()`` + an explicit ``conn`` parameter on every
builder) and are expected to fail with ``AttributeError``/``TypeError`` against
pre-fix code — that failure *is* the reproduction of the defect the roadmap names
(no per-request isolation exists to test). They must pass unchanged once S07 lands.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from paper_rag.config import AppConfig
from paper_rag.core import DeterministicHashEmbedder, VectorStore
from paper_rag.db import Database, ensure_bootstrap
from paper_rag.gui import GuiDeps
from paper_rag.policy import PolicyEngine
from paper_rag.providers import ProviderRegistry

CFG = """
providers:
  fake: {{type: openai-compatible, base_url: http://localhost:1/v1, requires_api_key: false}}
models:
  fake/model: {{provider: fake, retention_class: local-only}}
tasks:
  ask: {{models: [fake/model]}}
  proof_guidance: {{models: [fake/model]}}
  formalization: {{models: [fake/model], require_tool_execution: false}}
collections:
  public-papers: {{visibility: public}}
chunking: {{size: 220, overlap: 30}}
retrieval: {{top_k: 5, embedder: test-hash}}
paths:
  db: {db_path}
  chroma: {chroma_path}
  raw_pdfs: {raw_path}
  golden: {golden_path}
  reports: {reports_path}
"""


@pytest.fixture
def deps(tmp_path: Path) -> GuiDeps:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        CFG.format(
            db_path=tmp_path / "data.sqlite3",
            chroma_path=tmp_path / "chroma",
            raw_path=tmp_path / "raw",
            golden_path=tmp_path / "golden",
            reports_path=tmp_path / "reports",
        )
    )
    config = AppConfig.load(config_path, env={})
    # S07: check_same_thread reverts to the safe default (True) -- every caller now
    # gets its own connection instead of sharing one across threads.
    database = Database(tmp_path / "data.sqlite3")
    database.migrate()
    with database.connection() as conn:
        ids = ensure_bootstrap(conn, config)
    project_id = str(ids["project_id"])

    embedder = DeterministicHashEmbedder()
    # S07: the long-lived ChunkFtsIndex bound through VectorStore is removed; lexical
    # indexing now happens per-call via an explicit fts override on add_chunks.
    store = VectorStore(tmp_path / "chroma", embedder, fts=None)

    def provider_factory(
        prompt_version: str, selected_config: AppConfig, conn: sqlite3.Connection
    ) -> ProviderRegistry:
        raise AssertionError("not exercised in these tests")

    return GuiDeps(
        config=config,
        engine=PolicyEngine(config),
        provider_factory=provider_factory,
        database=database,
        store=store,
        statements_index=None,  # type: ignore[arg-type]
        cards_index=None,  # type: ignore[arg-type]
        project_id=project_id,
    )


def test_request_connection_yields_a_fresh_connection_each_time(deps: GuiDeps) -> None:
    with deps.request_connection() as first:
        pass
    with deps.request_connection() as second:
        pass
    assert first is not second


def test_ask_deps_requires_an_explicit_connection(deps: GuiDeps) -> None:
    with deps.request_connection() as conn:
        ask_deps = deps.ask_deps(conn=conn, collection="default", mode="baseline")
    assert ask_deps.scope.project_id == deps.project_id
    assert ask_deps.scope.collection_name == "default"


def test_socratic_deps_requires_an_explicit_connection(deps: GuiDeps) -> None:
    with deps.request_connection() as conn:
        socratic_deps = deps.socratic_deps(conn=conn, collection="default")
    assert socratic_deps.project_id == deps.project_id


def test_formalization_deps_requires_an_explicit_connection(deps: GuiDeps) -> None:
    with deps.request_connection() as conn:
        formalization_deps = deps.formalization_deps(conn=conn, collection="default")
    assert formalization_deps.project_id == deps.project_id


def test_collections_repo_requires_an_explicit_connection(deps: GuiDeps) -> None:
    with deps.request_connection() as conn:
        repo = deps.collections_repo(conn)
        assert repo.get_by_project_and_name(deps.project_id, "public-papers") is not None
