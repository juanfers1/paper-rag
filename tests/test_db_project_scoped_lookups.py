"""S07 — project-scoped GUI detail lookups fail closed on a guessed cross-project id.

Red-first: ``SocraticSessionsRepo.get`` and ``FormalizationSessionsRepo.get`` are
id-only lookups with no project filter (pre-S07). These tests exercise the new,
additive ``get_for_project`` siblings (ADR-043, same pattern as S03/ADR-042's
``CollectionsRepo.get_by_project_and_name``): the existing unscoped ``get`` is left
untouched, but any GUI detail/mutation route reached by this work must use the
scoped method so a session id from project A can never be read back under project B.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from paper_rag.config import AppConfig
from paper_rag.db import Database, FormalizationSessionsRepo, SocraticSessionsRepo, ensure_bootstrap

pytestmark = pytest.mark.security_regression

CFG = """
providers:
  local: {type: openai-compatible, base_url: http://localhost:8000/v1, requires_api_key: false}
models:
  local/llama: {provider: local, retention_class: local-only}
tasks:
  ask: {models: [local/llama]}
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


def _insert_project(conn, *, user_id: str, name: str) -> str:
    project_id = uuid.uuid4().hex
    with conn:
        conn.execute(
            "INSERT INTO projects (id, user_id, name) VALUES (?, ?, ?)",
            (project_id, user_id, name),
        )
    return project_id


def test_socratic_session_get_for_project_returns_none_for_a_guessed_foreign_id(
    db: Database, config: AppConfig
) -> None:
    conn = db.connect()
    ids = ensure_bootstrap(conn, config)
    other_project = _insert_project(conn, user_id=ids["user_id"], name="other-project")
    sessions = SocraticSessionsRepo(conn)
    session_id = sessions.create(
        project_id=ids["project_id"],
        statement="Prove every finite subgroup is cyclic.",
        user_progress="",
    )

    # Owning project: found.
    assert sessions.get_for_project(session_id, ids["project_id"]) is not None
    # A different project guessing the same id: must fail closed, not find it.
    assert sessions.get_for_project(session_id, other_project) is None
    # The pre-existing unscoped lookup is untouched (still finds it by id alone).
    assert sessions.get(session_id) is not None


def test_formalization_session_get_for_project_returns_none_for_a_guessed_foreign_id(
    db: Database, config: AppConfig
) -> None:
    conn = db.connect()
    ids = ensure_bootstrap(conn, config)
    other_project = _insert_project(conn, user_id=ids["user_id"], name="other-project")
    sessions = FormalizationSessionsRepo(conn)
    session_id = sessions.create(
        project_id=ids["project_id"],
        statement_text="Every finite subgroup of a field's multiplicative group is cyclic.",
    )

    assert sessions.get_for_project(session_id, ids["project_id"]) is not None
    assert sessions.get_for_project(session_id, other_project) is None
    assert sessions.get(session_id) is not None
