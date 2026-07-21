"""FastAPI factory for the thin web GUI (ADR-036, ADR-040).

``create_app(deps)`` is a pure factory: it wires routes, a Jinja2 template environment, and
a static-files mount against the already-built ``GuiDeps``. It performs no network or DB
side effects at import or call time. ``run_server(config, *, env, project_dir,
client_factory, ...)`` is the operator entry point: it builds ``GuiDeps`` (mirroring
``cli.py::Runtime``) and launches uvicorn on the loopback address validated by the CLI
command.

ADR-040: ``gui/`` never imports the provider-construction helper or any provider SDK
client. Provider transports are constructed by the caller-supplied ``client_factory``
(built in ``cli.py``, which is exempt from the provider-ban invariant, exactly as it
builds the registry for every other CLI command).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from paper_rag.config import AppConfig
from paper_rag.core import Embedder, SentenceTransformerEmbedder, VectorStore
from paper_rag.db import (
    Database,
    JobsRepo,
    ProviderCallsRepo,
    ensure_bootstrap,
)
from paper_rag.errors import ConfigError
from paper_rag.gui.deps import GuiDeps
from paper_rag.gui.views import ask, browse, formalize, socratic
from paper_rag.policy import PolicyEngine
from paper_rag.providers import LLMProvider, ProviderRegistry
from paper_rag.retrieval import (
    STATEMENTS_COLLECTION,
    TECHNIQUE_CARDS_COLLECTION,
    ChunkFtsIndex,
    EmbeddingIndex,
)

logger = logging.getLogger(__name__)

_PACKAGE_DIR = Path(__file__).resolve().parent
_TEMPLATES_DIR = _PACKAGE_DIR / "templates"
_STATIC_DIR = _PACKAGE_DIR / "static"

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

# Client factory seam: (config) -> {provider_name: LLMProvider}. Built by the CLI (which
# is exempt from the provider-ban invariant) and injected here so the GUI package never
# imports the provider-construction helper or any provider SDK client (ADR-040).
ClientFactory = Callable[[AppConfig], Mapping[str, LLMProvider]]


def create_app(deps: GuiDeps) -> FastAPI:
    """Pure factory: routes + templates + static mount over ``deps``. No side effects."""
    app = FastAPI(title="paper-rag GUI", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
    templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))
    # Expose GUI toggles to every template (base.html uses them for nav).
    templates.env.globals["enable_socratic"] = deps.config.gui.enable_socratic
    templates.env.globals["enable_formalize"] = deps.config.gui.enable_formalize

    app.state.deps = deps
    app.state.templates = templates

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> JSONResponse:
        return JSONResponse({"status": "ok"})

    app.include_router(browse.router)
    app.include_router(ask.router)
    app.include_router(socratic.router)
    app.include_router(formalize.router)
    return app


def _resolve_path(configured: Path, project_dir: Path) -> Path:
    return configured if configured.is_absolute() else (project_dir / configured)


def _make_embedder(model_name: str) -> Embedder:
    return SentenceTransformerEmbedder(model_name)


def _build_deps(
    config: AppConfig,
    *,
    project_dir: Path,
    client_factory: ClientFactory,
    embedder: Embedder | None = None,
) -> GuiDeps:
    """Build ``GuiDeps`` from config + a caller-supplied client factory.

    Mirrors ``cli.py::Runtime`` wiring without importing provider clients (ADR-040). The
    ``client_factory`` is the only seam through which provider transports enter the GUI.
    """
    db_path = _resolve_path(config.paths.db, project_dir)
    chroma_path = _resolve_path(config.paths.chroma, project_dir)
    database = Database(db_path, check_same_thread=False)
    database.migrate()
    connection = database.connect()
    ids = ensure_bootstrap(connection, config)
    project_id = str(ids["project_id"])

    selected_embedder = (
        embedder if embedder is not None else _make_embedder(config.retrieval.embedder)
    )
    store = VectorStore(chroma_path, selected_embedder, fts=ChunkFtsIndex(connection))
    statements_index = EmbeddingIndex(chroma_path, selected_embedder, STATEMENTS_COLLECTION)
    cards_index = EmbeddingIndex(chroma_path, selected_embedder, TECHNIQUE_CARDS_COLLECTION)

    engine = PolicyEngine(config)

    def provider_factory(prompt_version: str, selected_config: AppConfig) -> ProviderRegistry:
        clients = client_factory(selected_config)
        conn = database.connect()
        return ProviderRegistry(
            selected_config,
            JobsRepo(conn),
            ProviderCallsRepo(conn),
            clients,
            project_id=project_id,
            prompt_version=prompt_version,
            secret_values=[],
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


def run_server(
    config: AppConfig,
    *,
    project_dir: Path,
    client_factory: ClientFactory,
    host: str | None = None,
    port: int | None = None,
    embedder: Embedder | None = None,
) -> None:
    """Operator entry point: build deps and launch uvicorn on the validated loopback address."""
    selected_host = host or config.gui.host
    selected_port = port or config.gui.port
    if selected_host not in _LOOPBACK_HOSTS:
        raise ConfigError(f"refusing non-loopback host '{selected_host}' (ADR-036: loopback only)")
    deps = _build_deps(
        config,
        project_dir=project_dir,
        client_factory=client_factory,
        embedder=embedder,
    )
    app = create_app(deps)

    import uvicorn

    logger.info("starting paper-rag GUI on %s:%d (loopback only)", selected_host, selected_port)
    uvicorn.run(app, host=selected_host, port=selected_port, log_level="info")
