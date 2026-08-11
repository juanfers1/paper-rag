from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import replace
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
from paper_rag.db import (
    Database,
    JobsRepo,
    ProviderCallsRepo,
    SourceDocumentsRepo,
    ensure_bootstrap,
)
from paper_rag.formalization import FakeLeanCompiler
from paper_rag.gui import GuiDeps, create_app
from paper_rag.gui.containment import PdfContainmentMiddleware
from paper_rag.policy import PolicyEngine
from paper_rag.providers import (
    ContainedProvider,
    GenerationRequest,
    GenerationResult,
    LLMProvider,
    ProviderRegistry,
)
from paper_rag.providers.retry import RetryPolicy
from paper_rag.retrieval import (
    STATEMENTS_COLLECTION,
    TECHNIQUE_CARDS_COLLECTION,
    EmbeddingIndex,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _csrf(client: TestClient) -> str:
    """Extract the per-process CSRF token from the app state (F7 ADR-039 §Q4)."""
    return client.app.state.csrf_token  # type: ignore[no-untyped-def]


def _post(client: TestClient, url: str, data: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    """POST helper that injects the CSRF token automatically."""
    payload = dict(data or {})
    payload.setdefault("csrf_token", _csrf(client))
    return client.post(url, data=payload)


class GUIProvider:
    """Minimal fake provider; returns task-appropriate canned output."""

    def generate(
        self,
        model_id: str,
        request: GenerationRequest,
    ) -> GenerationResult:
        if request.task == "proof_guidance":
            # A valid N1 hint: a question, not a technique name or proof step.
            text = "What broad area does the goal suggest?"
        elif request.task == "formalization":
            step = request.metadata.get("formalization_step")
            if step == "interpretation":
                text = json.dumps(
                    {
                        "informal_statement": "Every finite subgroup of F* is cyclic.",
                        "hypotheses": ["G is a finite subgroup of F*"],
                        "conclusion": "G is cyclic",
                        "math_objects": ["field", "subgroup"],
                    }
                )
            elif step == "statement_generation":
                text = (
                    "```lean\n"
                    "theorem finite_subgroup_cyclic (G : Type*) [Group G] : True := by sorry\n"
                    "```"
                )
            else:
                text = "(fake formalization)"
        else:
            text = "(fake answer)"
        return GenerationResult(
            text=text,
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

    database = Database(tmp_path / "data.sqlite3")
    database.migrate()
    with database.connection() as bootstrap_conn:
        ids = ensure_bootstrap(bootstrap_conn, config)
        SourceDocumentsRepo(bootstrap_conn).upsert(
            collection_id=ids["default_collection_id"],
            external_id="fixture-scope-anchor",
            title="Fixture scope anchor",
            content_hash="a" * 64,
        )
    project_id = str(ids["project_id"])

    embedder = DeterministicHashEmbedder()
    store = VectorStore(tmp_path / "chroma", embedder)
    statements_index = EmbeddingIndex(tmp_path / "chroma", embedder, STATEMENTS_COLLECTION)
    cards_index = EmbeddingIndex(tmp_path / "chroma", embedder, TECHNIQUE_CARDS_COLLECTION)
    engine = PolicyEngine(config)

    def provider_factory(
        prompt_version: str, selected_config: AppConfig, conn: sqlite3.Connection
    ) -> ProviderRegistry:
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


@pytest.mark.concurrency
def test_healthz_remains_responsive_while_provider_partition_is_saturated(
    gui_deps: GuiDeps,
) -> None:
    _index_a_paper(gui_deps)
    entered = threading.Event()
    release = threading.Event()

    class BlockingProvider:
        def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
            entered.set()
            assert release.wait(timeout=2)
            return GUIProvider().generate(model_id, request)

    bounded = ContainedProvider(
        BlockingProvider(),
        provider_name="fake",
        is_local=True,
        remote_sends_allowed=False,
        max_concurrency_per_task=1,
        concurrency_acquire_timeout_s=0,
    )

    def provider_factory(
        prompt_version: str, selected_config: AppConfig, conn: sqlite3.Connection
    ) -> ProviderRegistry:
        return ProviderRegistry(
            selected_config,
            JobsRepo(conn),
            ProviderCallsRepo(conn),
            {"fake": bounded},
            project_id=gui_deps.project_id,
            prompt_version=prompt_version,
            retry=RetryPolicy(max_attempts=1),
        )

    deps = replace(gui_deps, provider_factory=provider_factory)
    app = create_app(deps)
    first_client = TestClient(app)
    second_client = TestClient(app)
    first_responses: list = []

    def first_route() -> None:
        first_responses.append(
            _post(
                first_client,
                "/ask",
                data={
                    "question": "first question",
                    "mode": "baseline",
                    "collection": "",
                    "confirmed": "on",
                },
            )
        )

    worker = threading.Thread(target=first_route)
    worker.start()
    assert entered.wait(timeout=1)
    try:
        saturated = _post(
            second_client,
            "/ask",
            data={
                "question": "second question",
                "mode": "baseline",
                "collection": "",
                "confirmed": "on",
            },
        )
        assert saturated.status_code == 200
        assert "saturated" in saturated.text
        health = second_client.get("/healthz")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}
    finally:
        release.set()
        worker.join(timeout=2)
    assert not worker.is_alive()
    assert first_responses[0].status_code == 200


def test_index_renders_overview(gui_deps: GuiDeps) -> None:
    client = TestClient(create_app(gui_deps))
    response = client.get("/")
    assert response.status_code == 200
    assert "What are we working on?" in response.text
    assert "Explore" in response.text
    assert "Guided proof" in response.text
    assert "Lean" in response.text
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
    """Index a fixture PDF and its canonical default-collection membership."""
    paper = ingest_pdf(FIXTURES / "category-theory.pdf")
    chunks = chunk_paper(paper, ChunkingConfig(size=220, overlap=30))
    deps.store.add_chunks(chunks)
    with deps.request_connection() as connection:
        default_collection = deps.collections_repo(connection).get_by_project_and_name(
            deps.project_id, "default"
        )
        assert default_collection is not None
        SourceDocumentsRepo(connection).upsert(
            collection_id=str(default_collection["id"]),
            external_id=paper.id,
            title=paper.title,
            content_hash=paper.content_hash,
            metadata={"authors": paper.authors, "source_path": str(paper.source_path)},
        )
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


# --- F3: Ask surface (ADR-038 + ADR-039) -------------------------------------------


def test_ask_form_renders_with_mode_and_collection_pickers(gui_deps: GuiDeps) -> None:
    client = TestClient(create_app(gui_deps))
    response = client.get("/ask")
    assert response.status_code == 200
    assert 'name="mode"' in response.text
    assert 'name="collection"' in response.text
    assert "public-papers" in response.text
    # private-notes must NOT appear in the picker without opt-in
    assert "private-notes" not in response.text


def test_ask_preview_shows_estimate_without_provider_call(gui_deps: GuiDeps) -> None:
    """ADR-039: preview is a POST that builds a CostPreview but makes no provider call."""
    client = TestClient(create_app(gui_deps))
    response = _post(
        client,
        "/ask/preview",
        data={"question": "What is Yoneda?", "mode": "baseline", "collection": ""},
    )
    assert response.status_code == 200
    assert "Cost preview" in response.text
    assert "No provider call has been made" in response.text
    # The fake provider's answer must NOT appear in the preview
    assert "(fake answer)" not in response.text


def test_ask_confirm_renders_answer_with_sources(gui_deps: GuiDeps) -> None:
    _index_a_paper(gui_deps)
    client = TestClient(create_app(gui_deps))
    response = _post(
        client,
        "/ask",
        data={
            "question": "What does Yoneda say?",
            "mode": "baseline",
            "collection": "",
            "confirmed": "on",
        },
    )
    assert response.status_code == 200
    assert "Answer" in response.text
    assert "(fake answer)" in response.text
    assert "Sources" in response.text
    assert "record_id" in response.text


def test_ask_confirm_without_confirmation_re_renders_form(gui_deps: GuiDeps) -> None:
    """ADR-039: the confirm step requires an explicit confirmation checkbox."""
    _index_a_paper(gui_deps)
    client = TestClient(create_app(gui_deps))
    response = _post(
        client,
        "/ask",
        data={
            "question": "What does Yoneda say?",
            "mode": "baseline",
            "collection": "",
            "confirmed": "",
        },
    )
    assert response.status_code == 200
    assert "Confirmation is required" in response.text
    assert "(fake answer)" not in response.text


def test_ask_preview_rejects_private_collection_without_opt_in(gui_deps: GuiDeps) -> None:
    """ADR-037: private collections are blocked on the query path without allow_private."""
    client = TestClient(create_app(gui_deps))
    response = _post(
        client,
        "/ask/preview",
        data={
            "question": "secret query",
            "mode": "baseline",
            "collection": "private-notes",
            "allow_private": "",
        },
    )
    assert response.status_code == 200
    assert "private" in response.text.lower()
    assert "explicit opt-in" in response.text
    assert "Cost preview" not in response.text


def test_ask_preview_accepts_private_collection_with_opt_in(gui_deps: GuiDeps) -> None:
    """ADR-037: private collections are queryable with explicit allow_private."""
    _index_a_paper(gui_deps)
    client = TestClient(create_app(gui_deps))
    response = _post(
        client,
        "/ask/preview",
        data={
            "question": "secret query",
            "mode": "baseline",
            "collection": "private-notes",
            "allow_private": "on",
        },
    )
    assert response.status_code == 200
    assert "Cost preview" in response.text


# --- F4: Socratic surface ----------------------------------------------------------


def _gui_deps_with_provider(
    tmp_path: Path,
    provider: LLMProvider,
) -> GuiDeps:
    """Build GuiDeps with a custom provider (for guard-violation tests)."""
    config_path = tmp_path / "config_with_provider.yaml"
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
chunking: {{size: 220, overlap: 30}}
retrieval: {{top_k: 5, embedder: test-hash}}
paths:
  db: {tmp_path / "data_p.sqlite3"}
  chroma: {tmp_path / "chroma_p"}
  raw_pdfs: {tmp_path / "raw_p"}
  golden: {tmp_path / "golden_p"}
  reports: {tmp_path / "reports_p"}
"""
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "data_p.sqlite3")
    database.migrate()
    with database.connection() as bootstrap_conn:
        ids = ensure_bootstrap(bootstrap_conn, config)
    project_id = str(ids["project_id"])
    embedder = DeterministicHashEmbedder()
    store = VectorStore(tmp_path / "chroma_p", embedder)
    statements_index = EmbeddingIndex(tmp_path / "chroma_p", embedder, STATEMENTS_COLLECTION)
    cards_index = EmbeddingIndex(tmp_path / "chroma_p", embedder, TECHNIQUE_CARDS_COLLECTION)
    engine = PolicyEngine(config)

    def provider_factory(
        prompt_version: str, selected_config: AppConfig, conn: sqlite3.Connection
    ) -> ProviderRegistry:
        return ProviderRegistry(
            selected_config,
            JobsRepo(conn),
            ProviderCallsRepo(conn),
            {"fake": provider},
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


def test_socratic_list_empty(gui_deps: GuiDeps) -> None:
    client = TestClient(create_app(gui_deps))
    response = client.get("/socratic")
    assert response.status_code == 200
    assert "No Socratic sessions yet" in response.text


def test_socratic_start_form_renders(gui_deps: GuiDeps) -> None:
    client = TestClient(create_app(gui_deps))
    response = client.get("/socratic/start")
    assert response.status_code == 200
    assert 'name="statement"' in response.text
    assert 'name="progress"' in response.text


def test_socratic_start_preview_shows_estimate(gui_deps: GuiDeps) -> None:
    client = TestClient(create_app(gui_deps))
    response = _post(
        client,
        "/socratic/start/preview",
        data={"statement": "Prove the theorem.", "progress": ""},
    )
    assert response.status_code == 200
    assert "Cost preview" in response.text
    assert "No provider call has been made" in response.text


def test_socratic_start_without_validated_proof_refuses_without_model_hint(
    gui_deps: GuiDeps,
) -> None:
    _index_a_paper(gui_deps)
    client = TestClient(create_app(gui_deps))
    response = _post(
        client,
        "/socratic/start",
        data={"statement": "Prove the theorem.", "progress": "", "confirmed": "on"},
    )
    assert response.status_code == 200
    assert "Proof guide" in response.text
    assert "N1" in response.text
    assert "require authorized analogous corpus material" in response.text
    assert "What broad area does the goal suggest?" not in response.text
    assert "Hint provenance" in response.text


def test_socratic_start_confirm_without_confirmation_re_renders_form(gui_deps: GuiDeps) -> None:
    client = TestClient(create_app(gui_deps))
    response = _post(
        client,
        "/socratic/start",
        data={"statement": "Prove the theorem.", "progress": "", "confirmed": ""},
    )
    assert response.status_code == 200
    assert "Confirmation is required" in response.text


def test_socratic_session_detail_renders_turns(gui_deps: GuiDeps) -> None:
    _index_a_paper(gui_deps)
    client = TestClient(create_app(gui_deps))
    # Start a session first
    start_response = _post(
        client,
        "/socratic/start",
        data={"statement": "Prove the theorem.", "progress": "", "confirmed": "on"},
    )
    assert start_response.status_code == 200
    # Extract session_id from the page
    import re

    match = re.search(r"/socratic/([a-f0-9-]+)", start_response.text)
    assert match is not None
    session_id = match.group(1)
    # View the session detail
    response = client.get(f"/socratic/{session_id}")
    assert response.status_code == 200
    assert "N1" in response.text
    assert "require authorized analogous corpus material" in response.text


def test_socratic_guard_violation_renders_refusal(tmp_path: Path) -> None:
    """F4: a guard-violating hint is withheld and the refusal + violations are rendered.

    The Socratic guard (ADR-026) only fires on grounded sessions. We replicate the
    ``socratic_env`` pattern from ``test_socratic_engine.py``: insert a validated proof
    unit + technique card, then monkeypatch ``GuiDeps._fusion_deps`` to return a
    FusionDeps with mocked signals that always ground the statement.
    """

    class GuardViolatingProvider:
        def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
            # Leaks a technique name at N1 -> guard violates (ADR-026)
            return GenerationResult(
                text="Use induction immediately.",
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

    from paper_rag.config import PARSER_VERSION
    from paper_rag.db import (
        ProofUnitsRepo,
        SourceDocumentsRepo,
        TechniqueCardsRepo,
    )
    from paper_rag.retrieval import FusionDeps, SignalHit

    deps = _gui_deps_with_provider(tmp_path, GuardViolatingProvider())
    connection = deps.database.connect()
    units = ProofUnitsRepo(connection)
    cards = TechniqueCardsRepo(connection)
    document_id = SourceDocumentsRepo(connection).upsert(
        collection_id=deps.collections_repo(connection).get_by_project_and_name(
            deps.project_id, "public-papers"
        )["id"],
        external_id="paper-1",
        title="Finite Structures",
        content_hash="c" * 64,
    )
    jobs = JobsRepo(connection)
    segment_job, _ = jobs.get_or_create(
        project_id=deps.project_id,
        task_name="segmentation",
        idempotency_key="segment:paper-1",
        requested_model_id="fake/model",
        prompt_version="seg_v1",
        config_hash=deps.config.config_hash,
        input_content_hash="c" * 64,
    )
    units.add_proposed(
        unit_id="pu-socratic-fixture",
        source_document_id=document_id,
        paper_id="paper-1",
        statement_text="Every object in the family has a finite invariant.",
        proof_text=(
            "Take the least counterexample and restrict to a smaller object before applying "
            "the inductive hypothesis to the remaining finite structure."
        ),
        char_start=0,
        char_end=180,
        statement_char_start=0,
        statement_char_end=55,
        proof_char_start=56,
        proof_char_end=180,
        statement_kind="theorem",
        parser_version=PARSER_VERSION,
        job_id=segment_job,
    )
    units.set_review(
        "pu-socratic-fixture", status="validated", review_metadata={"reviewer": "owner"}
    )
    cards.add(
        card_id="tc-socratic-fixture",
        proof_unit_id="pu-socratic-fixture",
        job_id=segment_job,
        techniques=["induction"],
        summary="Reduce to a smaller finite object.",
        evidence_quotes=["least counterexample"],
        taxonomy_version="open-v0",
    )

    class GroundedSignal:
        def __init__(self, name: str) -> None:
            self.name = name
            self.unit_id = "pu-socratic-fixture"

        def retrieve(self, query: str, top_k: int, *, scope: object) -> list[SignalHit]:
            return [
                SignalHit(
                    signal=self.name,  # type: ignore[arg-type]
                    rank=1,
                    score=1.0,
                    paper_id="paper-1",
                    proof_id=self.unit_id,
                    text="A finite-structure statement.",
                    start_index=0,
                    parser_version=PARSER_VERSION,
                )
            ][:top_k]

    grounded_signals = {
        name: GroundedSignal(name) for name in ("statement", "technique", "lexical")
    }
    original_fusion_deps = deps._fusion_deps

    def mocked_fusion_deps(conn, *, top_k: int | None = None):  # type: ignore[no-untyped-def]
        # Reach into the real FusionDeps but swap signals for grounded mocks.
        real = original_fusion_deps(conn, top_k=top_k)
        return FusionDeps(
            config=real.config,
            signals=grounded_signals,
            proof_units=real.proof_units,
        )

    # Monkeypatch on the frozen dataclass via __class__ trick: easier to patch the method
    # on the instance by replacing the bound call. Use object.__setattr__ to bypass frozen.
    object.__setattr__(deps, "_fusion_deps", mocked_fusion_deps)

    client = TestClient(create_app(deps))
    response = _post(
        client,
        "/socratic/start",
        data={
            "statement": "Prove the theorem.",
            "progress": "",
            "collection": "public-papers",
            "confirmed": "on",
        },
    )
    assert response.status_code == 200
    assert "Hint withheld" in response.text
    assert "Why this hint was withheld" in response.text
    # The violating hint text must NOT be shown; only the safe refusal
    assert "Use induction immediately" not in response.text


# --- F5: Formalization surface (ADR-034 mandatory confirm + ADR-039) ---------------


def test_formalize_list_empty(gui_deps: GuiDeps) -> None:
    client = TestClient(create_app(gui_deps))
    response = client.get("/formalize")
    assert response.status_code == 200
    assert "No formalization sessions yet" in response.text


def test_formalize_start_form_renders(gui_deps: GuiDeps) -> None:
    client = TestClient(create_app(gui_deps))
    response = client.get("/formalize/start")
    assert response.status_code == 200
    assert 'name="statement"' in response.text


def test_formalize_full_flow_with_fake_lean_compiler(tmp_path: Path) -> None:
    """F5: start -> confirm -> generate -> elaborate with FakeLeanCompiler."""
    lean_project = tmp_path / "lean-project"
    lean_project.mkdir()
    (lean_project / "lean-toolchain").write_text("leanprover/lean4:v4.25.0")
    (lean_project / "lake-manifest.json").write_text('{"packages": []}')

    config_path = tmp_path / "config_formalize.yaml"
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
chunking: {{size: 220, overlap: 30}}
retrieval: {{top_k: 5, embedder: test-hash}}
formalization:
  lean_project_dir: {lean_project}
paths:
  db: {tmp_path / "data_f.sqlite3"}
  chroma: {tmp_path / "chroma_f"}
  raw_pdfs: {tmp_path / "raw_f"}
  golden: {tmp_path / "golden_f"}
  reports: {tmp_path / "reports_f"}
"""
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "data_f.sqlite3")
    database.migrate()
    with database.connection() as bootstrap_conn:
        ids = ensure_bootstrap(bootstrap_conn, config)
        SourceDocumentsRepo(bootstrap_conn).upsert(
            collection_id=ids["default_collection_id"],
            external_id="formalization-scope-anchor",
            title="Formalization scope anchor",
            content_hash="f" * 64,
        )
    project_id = str(ids["project_id"])
    embedder = DeterministicHashEmbedder()
    store = VectorStore(tmp_path / "chroma_f", embedder)
    statements_index = EmbeddingIndex(tmp_path / "chroma_f", embedder, STATEMENTS_COLLECTION)
    cards_index = EmbeddingIndex(tmp_path / "chroma_f", embedder, TECHNIQUE_CARDS_COLLECTION)
    engine = PolicyEngine(config)

    def provider_factory(
        prompt_version: str, selected_config: AppConfig, conn: sqlite3.Connection
    ) -> ProviderRegistry:
        return ProviderRegistry(
            selected_config,
            JobsRepo(conn),
            ProviderCallsRepo(conn),
            {"fake": GUIProvider()},
            project_id=project_id,
            prompt_version=prompt_version,
            retry=RetryPolicy(max_attempts=1),
        )

    deps = GuiDeps(
        config=config,
        engine=engine,
        provider_factory=provider_factory,
        database=database,
        store=store,
        statements_index=statements_index,
        cards_index=cards_index,
        project_id=project_id,
    )
    # Inject the FakeLeanCompiler so elaborate_statement works without a real toolchain.
    object.__setattr__(deps, "lean_compiler", lambda: FakeLeanCompiler())

    client = TestClient(create_app(deps))

    # 1. Start: preview then confirm
    preview = _post(
        client,
        "/formalize/start/preview",
        data={"statement": "Every finite subgroup of F* is cyclic.", "collection": ""},
    )
    assert preview.status_code == 200
    assert "Cost preview" in preview.text

    start = _post(
        client,
        "/formalize/start",
        data={
            "statement": "Every finite subgroup of F* is cyclic.",
            "collection": "",
            "confirmed": "on",
        },
    )
    assert start.status_code == 200
    assert "INTERPRETATION_PROPOSED" in start.text
    assert "Confirm meaning" in start.text
    # Extract session_id
    import re

    match = re.search(r"/formalize/([a-f0-9-]+)", start.text)
    assert match is not None
    session_id = match.group(1)

    # 2. Confirm interpretation (ADR-034 mandatory)
    confirm = _post(client, f"/formalize/{session_id}/confirm", data={})
    assert confirm.status_code == 200
    assert "INTERPRETATION_CONFIRMED" in confirm.text
    assert "Generate statement" in confirm.text

    # 3. Generate statement: preview then confirm
    gen_preview = _post(client, f"/formalize/{session_id}/generate/preview", data={})
    assert gen_preview.status_code == 200
    assert "Cost preview" in gen_preview.text

    generate = _post(
        client,
        f"/formalize/{session_id}/generate",
        data={"confirmed": "on"},
    )
    assert generate.status_code == 200
    assert "STATEMENT_GENERATED" in generate.text
    assert "sorry" in generate.text
    assert "Elaborate in sandbox" in generate.text

    # 4. Elaborate (FakeLeanCompiler returns a successful compile)
    elaborate = _post(client, f"/formalize/{session_id}/elaborate", data={})
    assert elaborate.status_code == 200
    assert "STATEMENT_ELABORATED" in elaborate.text
    assert "Compiler runs" in elaborate.text

    # 5. Proof search (preview -> confirmed search endpoint)
    search_preview = _post(client, f"/formalize/{session_id}/search/preview", data={})
    assert search_preview.status_code == 200
    assert "Cost preview" in search_preview.text
    assert f'action="/formalize/{session_id}/search"' in search_preview.text
    assert 'name="confirmed"' in search_preview.text
    # Must not route search confirm to /generate
    assert f'action="/formalize/{session_id}/generate"' not in search_preview.text

    # Session page search button must go to preview, not bare /search
    session_page = client.get(f"/formalize/{session_id}")
    assert session_page.status_code == 200
    assert f'action="/formalize/{session_id}/search/preview"' in session_page.text

    unconfirmed = _post(client, f"/formalize/{session_id}/search", data={})
    assert unconfirmed.status_code == 200
    assert "Confirmation is required" in unconfirmed.text

    search = _post(client, f"/formalize/{session_id}/search", data={"confirmed": "on"})
    assert search.status_code == 200
    assert "Proof Search Log" in search.text
    assert "PROVED 100%" not in search.text
    # Status must not be rewound / failed by a second elaboration path
    assert "FAILED" not in search.text or "LeanProjectNotConfigured" in search.text


def test_htmx_error_response_swapping(gui_deps: GuiDeps) -> None:
    """HTMX error cards: PaperRagError → 422 fragment + retarget headers (no nested #main)."""
    client = TestClient(create_app(gui_deps))
    token = _csrf(client)
    # Send an HTMX POST request targeting a non-existent session to trigger FormalizationError
    response = client.post(
        "/formalize/non-existent-session-id/generate",
        headers={"HX-Request": "true"},
        data={"csrf_token": token, "confirmed": "on"},
    )
    assert response.status_code == 422
    assert response.headers.get("HX-Retarget") == "#main"
    assert response.headers.get("HX-Reswap") == "innerHTML"
    assert response.headers.get("HX-Reselect") == ".canvas-content"
    assert response.headers.get("HX-Select") is None
    assert '<main id="main">' not in response.text
    assert 'class="canvas-content"' in response.text
    assert "alert-error" in response.text


def test_htmx_csrf_rejection_returns_swappable_fragment(gui_deps: GuiDeps) -> None:
    """CSRF 403 under HX-Request must retarget #main so HTMX can swap the error card."""
    client = TestClient(create_app(gui_deps))
    response = client.post(
        "/formalize/start",
        headers={"HX-Request": "true"},
        data={"statement": "x", "confirmed": "on", "csrf_token": "wrong-token"},
    )
    assert response.status_code == 403
    assert response.headers.get("HX-Retarget") == "#main"
    assert response.headers.get("HX-Reswap") == "innerHTML"
    assert "Security Request Rejected" in response.text
    assert 'class="canvas-content"' in response.text


def test_formalize_elaborate_fails_closed_without_lean_project_dir(gui_deps: GuiDeps) -> None:
    """F5: elaborate fails closed (LeanProjectNotConfigured) when lean_project_dir is unset."""
    client = TestClient(create_app(gui_deps))
    # Start + confirm + generate to reach STATEMENT_GENERATED
    start = _post(
        client,
        "/formalize/start",
        data={"statement": "Every finite subgroup of F* is cyclic.", "confirmed": "on"},
    )
    assert start.status_code == 200
    import re

    match = re.search(r"/formalize/([a-f0-9-]+)", start.text)
    assert match is not None
    session_id = match.group(1)

    confirm = _post(client, f"/formalize/{session_id}/confirm", data={})
    assert confirm.status_code == 200

    generate = _post(client, f"/formalize/{session_id}/generate", data={"confirmed": "on"})
    assert generate.status_code == 200
    assert "STATEMENT_GENERATED" in generate.text

    # Elaborate should fail closed because gui_deps fixture has no lean_project_dir
    elaborate = _post(client, f"/formalize/{session_id}/elaborate", data={})
    assert elaborate.status_code == 200
    assert "FAILED" in elaborate.text
    assert "LeanProjectNotConfigured" in elaborate.text


# --- F6: Visual polish + no-JS fallback -------------------------------------------


def test_base_template_includes_nav_and_skip_link(gui_deps: GuiDeps) -> None:
    """F6: the base template renders the accessibility skip link + nav for all surfaces."""
    client = TestClient(create_app(gui_deps))
    for path in ["/", "/papers", "/collections", "/ask", "/socratic", "/formalize", "/telemetry"]:
        response = client.get(path)
        assert response.status_code == 200, f"{path} failed"
        assert 'class="skip-link"' in response.text, f"{path} missing skip link"
        assert 'class="nav-links"' in response.text, f"{path} missing nav"
        assert "/static/styles.css" in response.text, f"{path} missing stylesheet"
        assert "/static/vendor/htmx.min.js" in response.text, f"{path} missing htmx"


def test_forms_work_without_htmx_no_js_required(gui_deps: GuiDeps) -> None:
    """F6: every form is a plain HTML form that POSTs without JS; HTMX is enhancement only.

    TestClient does not execute JavaScript, so this test exercises the no-JS fallback
    by construction. The preview→confirm→ask flow must complete end-to-end.
    """
    _index_a_paper(gui_deps)
    client = TestClient(create_app(gui_deps))
    # No JS runs; the plain HTML form submissions must work.
    preview = _post(
        client,
        "/ask/preview",
        data={"question": "What is Yoneda?", "mode": "baseline", "collection": ""},
    )
    assert preview.status_code == 200
    assert "Cost preview" in preview.text
    # The confirm form's hidden fields carry the question forward.
    assert 'type="hidden" name="question"' in preview.text
    answer = _post(
        client,
        "/ask",
        data={
            "question": "What is Yoneda?",
            "mode": "baseline",
            "collection": "",
            "confirmed": "on",
        },
    )
    assert answer.status_code == 200
    assert "(fake answer)" in answer.text


def test_responsive_meta_viewport_present(gui_deps: GuiDeps) -> None:
    """F6: the viewport meta tag is present for responsive layout."""
    client = TestClient(create_app(gui_deps))
    response = client.get("/")
    assert 'name="viewport"' in response.text
    assert "width=device-width" in response.text


def test_htmx_boost_attribute_on_body(gui_deps: GuiDeps) -> None:
    """F6: hx-boost progressive enhancement is on body; links still work without JS."""
    client = TestClient(create_app(gui_deps))
    response = client.get("/")
    assert 'hx-boost="true"' in response.text
    # Plain links still work without JS — TestClient follows them normally.
    papers = client.get("/papers")
    assert papers.status_code == 200


# --- F7: CSRF + hardening ----------------------------------------------------------


def test_csrf_rejects_post_without_token(gui_deps: GuiDeps) -> None:
    """F7 §Q4: POST without a CSRF token is rejected with 403."""
    client = TestClient(create_app(gui_deps))
    response = client.post(
        "/ask/preview",
        data={"question": "test", "mode": "baseline", "collection": ""},
    )
    assert response.status_code == 403
    assert "CSRF" in response.text


def test_csrf_rejects_post_with_wrong_token(gui_deps: GuiDeps) -> None:
    """F7 §Q4: POST with a wrong CSRF token is rejected with 403."""
    client = TestClient(create_app(gui_deps))
    response = client.post(
        "/ask/preview",
        data={
            "question": "test",
            "mode": "baseline",
            "collection": "",
            "csrf_token": "wrong-token",
        },
    )
    assert response.status_code == 403


def test_csrf_accepts_post_with_correct_token(gui_deps: GuiDeps) -> None:
    """F7 §Q4: POST with the correct CSRF token is accepted."""
    client = TestClient(create_app(gui_deps))
    token = client.app.state.csrf_token
    response = client.post(
        "/ask/preview",
        data={
            "question": "test",
            "mode": "baseline",
            "collection": "",
            "csrf_token": token,
        },
    )
    assert response.status_code == 200


def test_csrf_token_is_embedded_in_post_forms(gui_deps: GuiDeps) -> None:
    """F7 §Q4: every form template includes the csrf_token hidden field."""
    client = TestClient(create_app(gui_deps))
    for path in ["/ask", "/socratic/start", "/formalize/start"]:
        response = client.get(path)
        assert 'name="csrf_token"' in response.text, f"{path} missing csrf_token field"


def test_get_handlers_make_no_generation_calls(gui_deps: GuiDeps) -> None:
    """F7 ADR-039: GET handlers are pure reads (architecture-invariant test in
    test_architecture_invariants.py; this is a runtime confirmation that GET /ask
    does not call the provider)."""
    _index_a_paper(gui_deps)
    client = TestClient(create_app(gui_deps))
    response = client.get("/ask")
    assert response.status_code == 200
    assert "(fake answer)" not in response.text


# --- F8: Workbench shell + PDF upload --------------------------------------


def test_workbench_shell_renders_on_all_surfaces(gui_deps: GuiDeps) -> None:
    """The chat shell and off-canvas inspector wrap every surface."""
    client = TestClient(create_app(gui_deps))
    for path in ["/", "/papers", "/collections", "/ask", "/socratic", "/formalize", "/telemetry"]:
        response = client.get(path)
        assert response.status_code == 200, f"{path} failed"
        assert 'class="sidebar-left"' in response.text, f"{path} missing left sidebar"
        assert 'class="canvas-main"' in response.text, f"{path} missing canvas"
        assert 'class="sidebar-right"' in response.text, f"{path} missing right inspector"
        assert 'class="upload-dropzone"' in response.text, f"{path} missing upload box"


def test_index_chat_composer_and_modes_render(gui_deps: GuiDeps) -> None:
    """The home canvas exposes one composer that routes to all three math modes."""
    client = TestClient(create_app(gui_deps))
    response = client.get("/")
    assert response.status_code == 200
    assert "What are we working on?" in response.text
    assert "data-mode-router" in response.text
    assert 'value="ask"' in response.text
    assert 'value="socratic"' in response.text
    assert 'value="formalize"' in response.text
    assert 'data-mode="socratic"' in response.text
    assert 'data-mode="formalize"' in response.text


def test_conversation_routes_prefill_prompts_from_home(gui_deps: GuiDeps) -> None:
    """The unified home composer can hand its prompt to each specialist surface."""
    client = TestClient(create_app(gui_deps))

    ask = client.get("/ask", params={"question": "Explain Yoneda & adjunctions"})
    assert ask.status_code == 200
    assert "Explain Yoneda &amp; adjunctions" in ask.text

    socratic = client.get("/socratic/start", params={"statement": "Prove A < B"})
    assert socratic.status_code == 200
    assert "Prove A &lt; B" in socratic.text

    formalize = client.get(
        "/formalize/start",
        params={"statement": "Every finite subgroup is cyclic."},
    )
    assert formalize.status_code == 200
    assert "Every finite subgroup is cyclic." in formalize.text


def _app_without_pdf_containment(deps: GuiDeps):  # type: ignore[no-untyped-def]
    """Build the real app, then drop the S01 PDF containment layer (test construction).

    These two tests cover the *upload route's own logic* — suffix validation,
    ingestion, redirect — which S01 does not change. During S01 that route is
    unreachable in production: ``PdfContainmentMiddleware`` refuses it with a 403
    before the body is read, and ``tests/test_s01_containment.py`` asserts exactly
    that against the fully-wired app.

    The bypass is deliberately test-side surgery on an already-built app, not a
    production hook or a config flag. Sol's P1 #4 requires that no validated
    configuration can lift a containment gate, so the previous approach here
    (``tests/_capabilities.py`` flipping ``untrusted_pdf_ingestion`` to ``True``)
    is no longer available and must not be reintroduced. Adding a ``create_app``
    kwarg to skip the middleware would be the same defect wearing a different hat.

    When S11 + S12A + S12B lift the gate, delete this helper and let these tests
    run against the real stack again.
    """
    app = create_app(deps)
    app.user_middleware = [
        middleware
        for middleware in app.user_middleware
        if middleware.cls is not PdfContainmentMiddleware
    ]
    app.middleware_stack = app.build_middleware_stack()
    return app


def test_upload_paper_indexes_pdf_and_redirects(gui_deps: GuiDeps) -> None:
    """POST /papers/upload ingests a PDF like the CLI add-pdf command, then redirects.

    Runs below the S01 containment layer; see ``_app_without_pdf_containment``.
    """
    client = TestClient(_app_without_pdf_containment(gui_deps))
    token = _csrf(client)
    pdf_bytes = (FIXTURES / "category-theory.pdf").read_bytes()
    response = client.post(
        f"/papers/upload?csrf_token={token}",
        files={"file": ("category-theory.pdf", pdf_bytes, "application/pdf")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/papers"
    papers = client.get("/papers")
    assert papers.status_code == 200
    assert "Universal Properties" in papers.text
    assert "1 paper" in papers.text


def test_upload_paper_rejects_non_pdf(gui_deps: GuiDeps) -> None:
    """Non-PDF uploads re-render the papers page with an error banner (no redirect).

    Runs below the S01 containment layer; see ``_app_without_pdf_containment``.
    """
    client = TestClient(_app_without_pdf_containment(gui_deps))
    token = _csrf(client)
    response = client.post(
        f"/papers/upload?csrf_token={token}",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert response.status_code == 200
    assert "only PDF uploads are supported" in response.text
    assert "No papers indexed" in response.text


def test_upload_paper_requires_csrf_token(gui_deps: GuiDeps) -> None:
    """F7 §Q4: the multipart upload is rejected without a CSRF token.

    Runs below the S01 containment layer on purpose. Against the fully-wired app
    this test passed for the wrong reason: ``PdfContainmentMiddleware`` returns
    403 before CSRF ever executes, so it stayed green even with upload CSRF
    validation deleted. The assertion below therefore checks *which* refusal this
    is, not merely the status code.
    """
    client = TestClient(_app_without_pdf_containment(gui_deps))
    pdf_bytes = (FIXTURES / "category-theory.pdf").read_bytes()
    response = client.post(
        "/papers/upload",
        files={"file": ("category-theory.pdf", pdf_bytes, "application/pdf")},
    )
    assert response.status_code == 403
    assert "CSRF" in response.text, (
        "expected the CSRF refusal; got a different 403. If this is the containment "
        "card, the test is no longer exercising CSRF validation at all."
    )
    assert "containment-disabled" not in response.text


def test_formalize_lean_block_renders_sorry_highlight(gui_deps: GuiDeps) -> None:
    """The generated Lean statement renders as real (unescaped) sorry highlight markup."""
    client = TestClient(create_app(gui_deps))
    start = _post(
        client,
        "/formalize/start",
        data={"statement": "Every finite subgroup of F* is cyclic.", "confirmed": "on"},
    )
    assert start.status_code == 200
    import re

    match = re.search(r"/formalize/([a-f0-9-]+)", start.text)
    assert match is not None
    session_id = match.group(1)
    confirm = _post(client, f"/formalize/{session_id}/confirm", data={})
    assert confirm.status_code == 200
    generate = _post(client, f"/formalize/{session_id}/generate", data={"confirmed": "on"})
    assert generate.status_code == 200
    assert '<mark class="sorry-tag">sorry</mark>' in generate.text
    # The tag must be markup, not escaped text
    assert "&lt;mark" not in generate.text


def test_gui_error_page_renders_friendly_api_key_card(gui_deps: GuiDeps) -> None:
    """Uncaught exceptions and ProviderErrors render a user-friendly HTML error card."""
    from paper_rag.errors import ProviderError

    app = create_app(gui_deps)

    @app.get("/test-error")
    def _error_route() -> None:
        raise ProviderError("opencode-go requires_api_key: missing OPENCODE_GO_API_KEY")

    client = TestClient(app)
    response = client.get("/test-error")
    assert response.status_code == 422
    assert "Provider API Key Required" in response.text
    assert "Export your provider API key" in response.text
    assert "OPENCODE_GO_API_KEY" in response.text
