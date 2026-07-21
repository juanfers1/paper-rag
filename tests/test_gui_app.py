from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from paper_rag.config import AppConfig, ChunkingConfig
from paper_rag.core import (
    DeterministicHashEmbedder,
    VectorStore,
    chunk_paper,
    ingest_pdf,
)
from paper_rag.db import Database, JobsRepo, ProviderCallsRepo, ensure_bootstrap
from paper_rag.gui import GuiDeps, create_app
from paper_rag.policy import PolicyEngine
from paper_rag.providers import (
    GenerationRequest,
    GenerationResult,
    ProviderRegistry,
)
from paper_rag.providers.retry import RetryPolicy
from paper_rag.retrieval import (
    STATEMENTS_COLLECTION,
    TECHNIQUE_CARDS_COLLECTION,
    ChunkFtsIndex,
    EmbeddingIndex,
)

FIXTURES = Path(__file__).parent / "fixtures"


class GUIProvider:
    """Minimal fake provider; only used by surfaces that actually call the registry."""

    def generate(
        self,
        model_id: str,
        request: GenerationRequest,
    ) -> GenerationResult:
        return GenerationResult(
            text="(fake answer)",
            model_id=model_id,
            requested_model_id=model_id,
            provider="fake",
            input_tokens=1,
            output_tokens=1,
            stop_reason="stop",
            latency_ms=1,
            record_id=0,
            estimated_cost_usd=0.0,
        )


@pytest.fixture
def gui_deps(tmp_path: Path) -> GuiDeps:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"""
providers:
  fake: {{type: openai-compatible, base_url: http://localhost:1/v1, requires_api_key: false}}
models:
  fake/model: {{provider: fake, retention_class: local-only}}
tasks:
  ask: {{models: [fake/model]}}
  proof_guidance: {{models: [fake/model]}}
  formalization: {{models: [fake/model], require_tool_execution: false}}
  evaluation: {{fallback_disabled: true}}
collections:
  public-papers: {{visibility: public}}
  private-notes: {{visibility: private}}
chunking: {{size: 220, overlap: 30}}
retrieval: {{top_k: 5, embedder: test-hash}}
paths:
  db: {tmp_path / "data.sqlite3"}
  chroma: {tmp_path / "chroma"}
  raw_pdfs: {tmp_path / "raw"}
  golden: {tmp_path / "golden"}
  reports: {tmp_path / "reports"}
"""
    )
    config = AppConfig.load(config_path, env={})

    database = Database(tmp_path / "data.sqlite3", check_same_thread=False)
    database.migrate()
    connection = database.connect()
    ids = ensure_bootstrap(connection, config)
    project_id = str(ids["project_id"])

    embedder = DeterministicHashEmbedder()
    store = VectorStore(tmp_path / "chroma", embedder, fts=ChunkFtsIndex(connection))
    statements_index = EmbeddingIndex(tmp_path / "chroma", embedder, STATEMENTS_COLLECTION)
    cards_index = EmbeddingIndex(tmp_path / "chroma", embedder, TECHNIQUE_CARDS_COLLECTION)
    engine = PolicyEngine(config)

    def provider_factory(prompt_version: str, selected_config: AppConfig) -> ProviderRegistry:
        conn = database.connect()
        return ProviderRegistry(
            selected_config,
            JobsRepo(conn),
            ProviderCallsRepo(conn),
            {"fake": GUIProvider()},
            project_id=project_id,
            prompt_version=prompt_version,
            retry=RetryPolicy(max_attempts=1),
        )

    return GuiDeps(
        config=config,
        engine=engine,
        provider_factory=provider_factory,
        database=database,
        store=store,
        statements_index=statements_index,
        cards_index=cards_index,
        project_id=project_id,
    )


def test_healthz_returns_ok(gui_deps: GuiDeps) -> None:
    client = TestClient(create_app(gui_deps))
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_index_renders_overview(gui_deps: GuiDeps) -> None:
    client = TestClient(create_app(gui_deps))
    response = client.get("/")
    assert response.status_code == 200
    assert "paper-rag" in response.text
    assert "Thin web GUI" in response.text
    assert "Counts" in response.text
    assert "Telemetry" in response.text


def test_static_styles_css_is_served(gui_deps: GuiDeps) -> None:
    client = TestClient(create_app(gui_deps))
    response = client.get("/static/styles.css")
    assert response.status_code == 200
    assert "--color-bg" in response.text


def test_vendored_htmx_is_served(gui_deps: GuiDeps) -> None:
    client = TestClient(create_app(gui_deps))
    response = client.get("/static/vendor/htmx.min.js")
    assert response.status_code == 200
    assert "htmx" in response.text.lower()


def test_create_app_is_pure_factory_no_side_effects_at_import(gui_deps: GuiDeps) -> None:
    """ADR-036: create_app is a pure factory; calling it twice yields independent apps."""
    first = create_app(gui_deps)
    second = create_app(gui_deps)
    assert first is not second
    assert first.state.deps is gui_deps
    assert second.state.deps is gui_deps


def _index_a_paper(deps: GuiDeps) -> str:
    """Index a fixture PDF into the shared store; returns its paper_id."""
    paper = ingest_pdf(FIXTURES / "category-theory.pdf")
    chunks = chunk_paper(paper, ChunkingConfig(size=220, overlap=30))
    deps.store.add_chunks(chunks)
    return paper.id


def test_papers_lists_indexed_papers(gui_deps: GuiDeps) -> None:
    paper_id = _index_a_paper(gui_deps)
    client = TestClient(create_app(gui_deps))
    response = client.get("/papers")
    assert response.status_code == 200
    assert paper_id in response.text
    assert "Universal Properties" in response.text
    assert "1 paper" in response.text


def test_papers_empty_state(gui_deps: GuiDeps) -> None:
    client = TestClient(create_app(gui_deps))
    response = client.get("/papers")
    assert response.status_code == 200
    assert "No papers indexed" in response.text


def test_collections_lists_public_hides_private(gui_deps: GuiDeps) -> None:
    """ADR-037: private collections are excluded from the default listing."""
    client = TestClient(create_app(gui_deps))
    response = client.get("/collections")
    assert response.status_code == 200
    assert "public-papers" in response.text
    assert "badge-public" in response.text
    # private-notes is configured but must NOT appear in the default listing
    assert "private-notes" not in response.text
    assert "hidden by default" in response.text


def test_collections_include_private_reveals_private(gui_deps: GuiDeps) -> None:
    """ADR-037: ?include_private=1 opts into revealing private collections."""
    client = TestClient(create_app(gui_deps))
    response = client.get("/collections?include_private=1")
    assert response.status_code == 200
    assert "public-papers" in response.text
    assert "private-notes" in response.text
    assert "badge-private" in response.text
    assert "including private" in response.text


def test_telemetry_renders_reports(gui_deps: GuiDeps) -> None:
    client = TestClient(create_app(gui_deps))
    response = client.get("/telemetry")
    assert response.status_code == 200
    assert "Socratic telemetry" in response.text
    assert "Formalization telemetry" in response.text
