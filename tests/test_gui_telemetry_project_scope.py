"""S07 fix regression -- ``/telemetry`` must never leak another project's sessions.

Sol's PR #19 review found ``gui/views/browse.py``'s ``telemetry()`` route building both
reports without ``project_id``, so ``socratic/telemetry.py`` and
``formalization/telemetry.py`` called unscoped ``sessions.list_all()`` and every
project's sessions -- ids, statement text, and cost -- ended up in every project's
report. This is the route-level regression Sol required: seed a canary Socratic
session and a canary formalization session under project B, render project A's
``/telemetry`` response through the real route, and assert the project-B canary's id,
statement text, and cost occur zero times in it -- while project A's own data is
still present (a scoped-to-empty report would pass a naive "nothing leaked" check for
the wrong reason).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from paper_rag.config import AppConfig
from paper_rag.core import DeterministicHashEmbedder, VectorStore
from paper_rag.db import (
    Database,
    FormalizationSessionsRepo,
    JobsRepo,
    ProviderCallsRepo,
    SocraticSessionsRepo,
    SocraticTurnsRepo,
    ensure_bootstrap,
)
from paper_rag.gui import GuiDeps, create_app
from paper_rag.policy import PolicyEngine
from paper_rag.providers import GenerationRequest, GenerationResult, ProviderRegistry
from paper_rag.providers.retry import RetryPolicy
from paper_rag.retrieval import STATEMENTS_COLLECTION, TECHNIQUE_CARDS_COLLECTION, EmbeddingIndex

pytestmark = pytest.mark.security_regression

CFG = """
providers:
  fake: {{type: openai-compatible, base_url: http://localhost:1/v1, requires_api_key: false}}
models:
  fake/model: {{provider: fake, retention_class: local-only}}
tasks:
  ask: {{models: [fake/model]}}
  proof_guidance: {{models: [fake/model]}}
  formalization: {{models: [fake/model], require_tool_execution: false}}
chunking: {{size: 220, overlap: 30}}
retrieval: {{top_k: 5, embedder: test-hash}}
paths:
  db: {db_path}
  chroma: {chroma_path}
  raw_pdfs: {raw_path}
  golden: {golden_path}
  reports: {reports_path}
"""


class _UnusedProvider:
    """The telemetry route makes no provider calls; this should never be invoked."""

    def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
        raise AssertionError("telemetry route must not call a provider")


def _seed_socratic_session(
    *,
    sessions: SocraticSessionsRepo,
    turns: SocraticTurnsRepo,
    jobs: JobsRepo,
    calls: ProviderCallsRepo,
    project_id: str,
    session_id: str,
    statement: str,
    cost: float,
) -> None:
    sessions.create(
        project_id=project_id,
        statement=statement,
        user_progress="",
        session_id=session_id,
    )
    job_id, _ = jobs.get_or_create(
        project_id=project_id,
        task_name="proof_guidance",
        idempotency_key=f"{session_id}:1",
        requested_model_id="fake/model",
        prompt_version="hint_v1_n1",
        config_hash="config",
        input_content_hash=f"input:{session_id}",
        metadata={"socratic_session_id": session_id, "grounded": True},
    )
    jobs.finish(job_id, status="succeeded")
    turns.add(
        session_id=session_id,
        level=1,
        hint_text="What broad area does the goal suggest?",
        job_id=job_id,
        guard_passed=True,
        guard_violations=[],
        retrieval_context_ids=["pu-1"],
    )
    calls.insert(
        job_id=job_id,
        provider_name="fake",
        protocol="openai-compatible",
        requested_model_id="fake/model",
        effective_model_id="fake/model",
        status="ok",
        input_tokens=10,
        output_tokens=10,
        estimated_cost_usd=cost,
        pricing_snapshot=None,
        latency_ms=1,
        fallback_used=False,
    )


def _seed_formalization_session(
    *,
    sessions: FormalizationSessionsRepo,
    jobs: JobsRepo,
    calls: ProviderCallsRepo,
    project_id: str,
    session_id: str,
    statement: str,
    cost: float,
) -> None:
    sessions.create(project_id=project_id, statement_text=statement, session_id=session_id)
    job_id, _ = jobs.get_or_create(
        project_id=project_id,
        task_name="formalization",
        idempotency_key=f"{session_id}:interpretation",
        requested_model_id="fake/model",
        prompt_version="interpretation_v1",
        config_hash="config",
        input_content_hash=f"input:{session_id}",
        metadata={"formalization_session_id": session_id, "formalization_step": "interpretation"},
    )
    jobs.finish(job_id, status="succeeded")
    calls.insert(
        job_id=job_id,
        provider_name="fake",
        protocol="openai-compatible",
        requested_model_id="fake/model",
        effective_model_id="fake/model",
        status="ok",
        input_tokens=10,
        output_tokens=10,
        estimated_cost_usd=cost,
        pricing_snapshot=None,
        latency_ms=1,
        fallback_used=False,
    )


def test_telemetry_route_never_leaks_another_projects_sessions_text_or_cost(
    tmp_path: Path,
) -> None:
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
    database = Database(tmp_path / "data.sqlite3")
    database.migrate()
    with database.connection() as boot:
        ids = ensure_bootstrap(boot, config)
        project_a = str(ids["project_id"])
        other_project_id = "canary-project-b"
        with boot:
            boot.execute(
                "INSERT INTO projects (id, user_id, name) VALUES (?, ?, ?)",
                (other_project_id, str(ids["user_id"]), "project-b"),
            )

    with database.connection() as seed:
        socratic_sessions = SocraticSessionsRepo(seed)
        socratic_turns = SocraticTurnsRepo(seed)
        jobs = JobsRepo(seed)
        calls = ProviderCallsRepo(seed)
        formalization_sessions = FormalizationSessionsRepo(seed)

        _seed_socratic_session(
            sessions=socratic_sessions,
            turns=socratic_turns,
            jobs=jobs,
            calls=calls,
            project_id=project_a,
            session_id="session-a-socratic",
            statement="Project A's own socratic statement.",
            cost=0.01,
        )
        _seed_socratic_session(
            sessions=socratic_sessions,
            turns=socratic_turns,
            jobs=jobs,
            calls=calls,
            project_id=other_project_id,
            session_id="session-b-socratic-CANARY",
            statement="PROJECT-B-SOCRATIC-CANARY-STATEMENT-TEXT",
            cost=0.918273,
        )
        _seed_formalization_session(
            sessions=formalization_sessions,
            jobs=jobs,
            calls=calls,
            project_id=project_a,
            session_id="session-a-formalization",
            statement="Project A's own formalization statement.",
            cost=0.02,
        )
        _seed_formalization_session(
            sessions=formalization_sessions,
            jobs=jobs,
            calls=calls,
            project_id=other_project_id,
            session_id="session-b-formalization-CANARY",
            statement="PROJECT-B-FORMALIZATION-CANARY-STATEMENT-TEXT",
            cost=0.837465,
        )

    embedder = DeterministicHashEmbedder()
    store = VectorStore(tmp_path / "chroma", embedder)

    def provider_factory(
        prompt_version: str, selected_config: AppConfig, conn: sqlite3.Connection
    ) -> ProviderRegistry:
        return ProviderRegistry(
            selected_config,
            JobsRepo(conn),
            ProviderCallsRepo(conn),
            {"fake": _UnusedProvider()},
            project_id=project_a,
            prompt_version=prompt_version,
            retry=RetryPolicy(max_attempts=1),
        )

    deps_a = GuiDeps(
        config=config,
        engine=PolicyEngine(config),
        provider_factory=provider_factory,
        database=database,
        store=store,
        statements_index=EmbeddingIndex(tmp_path / "chroma", embedder, STATEMENTS_COLLECTION),
        cards_index=EmbeddingIndex(tmp_path / "chroma", embedder, TECHNIQUE_CARDS_COLLECTION),
        project_id=project_a,
    )
    client = TestClient(create_app(deps_a))
    response = client.get("/telemetry")
    assert response.status_code == 200

    # Canaries: none of project B's session ids, statement text, or distinctive cost
    # values may appear anywhere in project A's rendered telemetry response.
    assert "session-b-socratic-CANARY" not in response.text
    assert "PROJECT-B-SOCRATIC-CANARY-STATEMENT-TEXT" not in response.text
    assert "0.918273" not in response.text
    assert "session-b-formalization-CANARY" not in response.text
    assert "PROJECT-B-FORMALIZATION-CANARY-STATEMENT-TEXT" not in response.text
    assert "0.837465" not in response.text

    # Sanity: project A's own data is present, so the scoping isn't an accidental
    # empty report that would trivially pass the canary assertions above.
    assert "session-a-socratic" in response.text
    assert "session-a-formalization" in response.text
