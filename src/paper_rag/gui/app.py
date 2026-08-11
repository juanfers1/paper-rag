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

ADR-039 + §Q4: CSRF protection is enabled when ``config.gui.csrf_required`` is true (the
default). A per-process token is generated in ``create_app`` and embedded in every POST
form as a hidden ``csrf_token`` field (exposed as a Jinja2 global). A Starlette middleware
validates the token and the ``Origin`` header on every state-changing request. Even a
loopback port is reachable by other local processes/pages, so the token is not optional.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path
from threading import Lock
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from starlette.requests import Request as StarletteRequest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from paper_rag import storage
from paper_rag.config import AppConfig
from paper_rag.core import Embedder, SentenceTransformerEmbedder, VectorStore
from paper_rag.db import (
    Database,
    JobsRepo,
    ProviderCallsRepo,
    ensure_bootstrap,
)
from paper_rag.domain.locality import model_is_local
from paper_rag.errors import ConfigError, PaperRagError
from paper_rag.gui.containment import PdfContainmentMiddleware
from paper_rag.gui.deps import GuiDeps
from paper_rag.gui.views import ask, browse, formalize, socratic
from paper_rag.policy import PolicyEngine
from paper_rag.providers import LLMProvider, ProviderRegistry, provider_clients_cache_key
from paper_rag.retrieval import (
    STATEMENTS_COLLECTION,
    TECHNIQUE_CARDS_COLLECTION,
    EmbeddingIndex,
)

logger = logging.getLogger(__name__)

_PACKAGE_DIR = Path(__file__).resolve().parent
_TEMPLATES_DIR = _PACKAGE_DIR / "templates"
_STATIC_DIR = _PACKAGE_DIR / "static"

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _lean_highlight(source: str) -> Markup:
    """Escape Lean source, then tag ``sorry`` for the workbench code-block styling.

    Escaping happens first; the literal ``sorry`` contains no HTML metacharacters, so the
    post-escape replacement is safe and the rendered text still contains ``sorry``. The
    replace runs on a plain ``str`` — ``Markup.replace`` would re-escape the tag.
    """
    escaped = str(escape(source))
    return Markup(escaped.replace("sorry", '<mark class="sorry-tag">sorry</mark>'))


# Client factory seam: (config) -> {provider_name: LLMProvider}. Built by the CLI (which
# is exempt from the provider-ban invariant) and injected here so the GUI package never
# imports the provider-construction helper or any provider SDK client (ADR-040).
ClientFactory = Callable[[AppConfig], Mapping[str, LLMProvider]]


def create_app(deps: GuiDeps) -> FastAPI:
    """Pure factory: routes + templates + static mount over ``deps``. No side effects."""
    app = FastAPI(title="paper-rag GUI", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
    templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))
    env_globals: dict[str, Any] = cast(dict[str, Any], templates.env.globals)
    cfg = deps.config
    gui_cfg = getattr(cfg, "gui", None)
    retrieval_cfg = getattr(cfg, "retrieval", None)
    formalize_cfg = getattr(cfg, "formalization", None)

    # Expose GUI toggles to every template (base.html uses them for nav).
    env_globals["enable_socratic"] = getattr(gui_cfg, "enable_socratic", True)
    env_globals["enable_formalize"] = getattr(gui_cfg, "enable_formalize", True)
    # Workbench inspector context (right sidebar): static, config-derived defaults. These
    # are display-only — routing/retrieval policy is owned by config.yaml; wiring them to
    # the backend would change route signatures, which the GUI contract forbids.
    models_dict = getattr(cfg, "models", {})
    env_globals["gui_models"] = [
        {"id": model_id, "sampling": getattr(model, "sampling_parameters", True)}
        for model_id, model in models_dict.items()
    ]
    tasks_dict = getattr(cfg, "tasks", {})
    ask_task = tasks_dict.get("ask")
    ask_models = getattr(ask_task, "models", []) if ask_task is not None else []
    env_globals["gui_ask_chain"] = list(ask_models)
    env_globals["gui_top_k"] = getattr(retrieval_cfg, "top_k", 5)
    env_globals["gui_retrieval_mode"] = getattr(retrieval_cfg, "mode", "baseline")
    env_globals["gui_lean_toolchain"] = getattr(formalize_cfg, "lean_toolchain", "")
    env_globals["gui_lean_ready"] = getattr(formalize_cfg, "lean_project_dir", None) is not None
    # S01 honest UI (Sol P1 #5 + amendment 6). The previous rule treated
    # ``requires_api_key`` as the definition of "remote", which is not a locality
    # fact: an OpenAI-compatible server on a public HTTPS URL can set
    # ``requires_api_key: false`` and would have rendered "Private to this machine"
    # while egress was possible. It also inspected only the ``ask`` chain.
    #
    # The label is now computed with ``domain.locality`` — the same fail-closed
    # classifier ``ContainedProvider`` enforces with, so the text and the transport
    # can never disagree — across every excerpt-sending task chain reachable from
    # the displayed UI.
    # Derived from config, never hand-listed. A hand-maintained tuple was the
    # defect Sol found on the second review: it named ask/proof_guidance/
    # formalization and silently omitted ``segmentation`` and ``technique_cards``,
    # so a config routing those to a remote endpoint still rendered "Private to
    # this machine". Any task with a routable model chain can carry corpus text to
    # a provider, and enumerating them from config cannot drift when a task is
    # added — a list can, and did.
    task_chains: dict[str, list[str]] = {
        task_name: list(getattr(task_cfg, "models", []) or [])
        for task_name, task_cfg in (tasks_dict or {}).items()
    }

    remote_tasks = sorted(
        task_name
        for task_name, chain in task_chains.items()
        if any(not model_is_local(cfg, model_id) for model_id in chain)
    )
    env_globals["gui_remote_egress_possible"] = bool(remote_tasks)
    # Named so the sidebar can say *which* chains are remote rather than implying
    # the claim is only about "ask".
    env_globals["gui_remote_egress_tasks"] = remote_tasks
    # Amendment 6: state the posture plainly. S01 blocks every non-loopback
    # provider send, not only calls known to carry excerpts, so no caller can
    # escape by being labelled "non-RAG".
    env_globals["gui_s01_blocks_all_remote_sends"] = not bool(
        getattr(getattr(cfg, "capabilities", None), "remote_rag_generation", False)
    )
    templates.env.filters["lean_highlight"] = _lean_highlight

    # ADR-039 + §Q4: per-process CSRF token. Generated once per process, embedded in every
    # POST form as a hidden field, validated by the middleware below. Exposed as a Jinja2
    # global so templates can render it without each route passing it explicitly.
    csrf_token = secrets.token_hex(32)
    env_globals["csrf_token"] = csrf_token

    app.state.deps = deps
    app.state.templates = templates
    app.state.csrf_token = csrf_token
    app.state.csrf_required = getattr(gui_cfg, "csrf_required", True)

    if getattr(gui_cfg, "csrf_required", True):
        app.add_middleware(CsrfMiddleware)

    # S01 (Sol amendment 3): added LAST so Starlette places it OUTERMOST — above
    # CsrfMiddleware, which buffers the whole POST body, and above FastAPI's
    # multipart parsing. On the refusal path it never awaits receive() or the inner
    # app, which is the "zero body bytes before refusal" property S01 requires.
    # Config is injected here rather than read from app.state so the gate value is
    # frozen at wiring time.
    app.add_middleware(PdfContainmentMiddleware, config=cfg)

    def _htmx_error_fragment(ctx: dict[str, str]) -> str:
        """Inner canvas fragment only — never nest a second ``#main`` landmark."""
        hint_html = (
            f'<div style="margin-top:0.75rem; padding:0.75rem; background:var(--color-subtle); '
            f'border-radius:var(--radius-sm); font-size:0.9rem;">'
            f"<strong>💡 How to resolve:</strong> {ctx['hint']}</div>"
            if ctx.get("hint")
            else ""
        )
        return (
            f'<div class="canvas-content">'
            f'<div class="alert alert-error" style="border-left: 4px solid '
            f'var(--color-danger); padding: 1.25rem; margin-top: 1rem;">'
            f'<div style="font-weight:600; font-size:1.05rem; margin-bottom:0.5rem; '
            f'display:flex; align-items:center; gap:0.5rem;">'
            f"<span>{ctx['icon']}</span> {ctx['title']}</div>"
            f'<p style="margin-bottom:0.5rem;">{escape(ctx["message"])}</p>'
            f"{hint_html}"
            f"</div></div>"
        )

    _htmx_error_headers = {
        "HX-Retarget": "#main",
        "HX-Reswap": "innerHTML",
        # Override request hx-select so error fragments without #main still swap.
        "HX-Reselect": ".canvas-content",
    }

    @app.exception_handler(PaperRagError)
    async def paper_rag_exception_handler(request: Request, exc: PaperRagError) -> HTMLResponse:
        logger.warning("GUI request failed with PaperRagError: %s", exc)
        ctx = _format_error_context(exc)
        is_htmx = request.headers.get("HX-Request") == "true"
        if is_htmx:
            return HTMLResponse(
                content=_htmx_error_fragment(ctx),
                status_code=422,
                headers=_htmx_error_headers,
            )
        return templates.TemplateResponse(
            request,
            "error.html",
            {
                "title": ctx["title"],
                "error_type": ctx["error_type"],
                "icon": ctx["icon"],
                "message": ctx["message"],
                "hint": ctx["hint"],
                "details": ctx["details"],
            },
            status_code=422,
        )

    @app.exception_handler(Exception)
    async def unexpected_exception_handler(request: Request, exc: Exception) -> HTMLResponse:
        logger.exception("GUI request failed with unexpected exception: %s", exc)
        ctx = _format_error_context(exc)
        is_htmx = request.headers.get("HX-Request") == "true"
        if is_htmx:
            return HTMLResponse(
                content=_htmx_error_fragment(ctx),
                status_code=500,
                headers=_htmx_error_headers,
            )
        return templates.TemplateResponse(
            request,
            "error.html",
            {
                "title": ctx["title"],
                "error_type": ctx["error_type"],
                "icon": ctx["icon"],
                "message": ctx["message"],
                "hint": ctx["hint"],
                "details": ctx["details"],
            },
            status_code=500,
        )

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> JSONResponse:
        return JSONResponse({"status": "ok"})

    app.include_router(browse.router)
    app.include_router(ask.router)
    app.include_router(socratic.router)
    app.include_router(formalize.router)
    return app


def _format_error_context(exc: Exception) -> dict[str, str]:
    msg = str(exc)
    msg_lower = msg.lower()

    key_terms = [
        "api_key",
        "api key",
        "unauthorized",
        "authentication",
        "401",
        "403",
        "requires_api_key",
    ]
    if any(k in msg_lower for k in key_terms):
        return {
            "error_type": "🔑 API Key Missing",
            "icon": "🔑",
            "title": "Provider API Key Required",
            "message": "An API key is required to contact the selected LLM provider.",
            "hint": (
                "Export your provider API key in your terminal session before "
                "running paper-rag:<br>"
                "<code>export OPENCODE_GO_API_KEY=your_key</code><br>"
                "<code>export OPENAI_API_KEY=your_key</code><br>"
                "<code>export ANTHROPIC_API_KEY=your_key</code><br>"
                "or set credentials in your system environment."
            ),
            "details": msg,
        }

    lean_terms = ["lean_project_dir", "lake project", "lean-toolchain", "toolchain"]
    if any(k in msg_lower for k in lean_terms):
        return {
            "error_type": "📐 Lean 4 Toolchain",
            "icon": "📐",
            "title": "Lean Project Not Configured",
            "message": "Formalization and proof search require a pinned Lean 4 Lake project.",
            "hint": (
                'Set <code>formalization.lean_project_dir: "/path/to/lean-project"</code> '
                "in your <code>config.yaml</code>."
            ),
            "details": msg,
        }

    conn_terms = ["timeout", "connection", "connect", "unreachable", "503", "502"]
    if any(k in msg_lower for k in conn_terms):
        return {
            "error_type": "📡 Provider Connection Error",
            "icon": "📡",
            "title": "LLM Provider Connection Failed",
            "message": "Could not establish a connection to the configured LLM provider service.",
            "hint": "Check your network connection, proxy settings, or local server base URL.",
            "details": msg,
        }

    budget_terms = ["budget", "cost cap", "quota", "limit exceeded"]
    if any(k in msg_lower for k in budget_terms):
        return {
            "error_type": "💰 Cost Budget Exceeded",
            "icon": "💰",
            "title": "Session Cost Cap Reached",
            "message": "The cost budget limit for this session has been reached.",
            "hint": "Increase cost limit in <code>config.yaml</code> or reset session parameters.",
            "details": msg,
        }

    return {
        "error_type": "⚠️ Application Error",
        "icon": "⚠️",
        "title": exc.__class__.__name__,
        "message": msg or "An unexpected error occurred during request processing.",
        "hint": "Verify input parameters or check system logs for diagnostic details.",
        "details": msg,
    }


class CsrfMiddleware:
    """Pure ASGI CSRF middleware (preserves request body for re-reading).

    GET/HEAD/OPTIONS pass through (ADR-039: GET is pure). POST/PUT/PATCH/DELETE require:
    1. ``csrf_token`` form field matching ``app.state.csrf_token``.
    2. ``Origin`` header matching the loopback host (same-origin check), when present.
    Mismatches return 403. The request body is buffered so the route handler's
    ``Form(...)`` parameters still work after the middleware reads the form.
    """

    _SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") not in (
            "POST",
            "PUT",
            "PATCH",
            "DELETE",
        ):
            await self._app(scope, receive, send)
            return

        # Buffer the request body so it can be re-read by the route handler.
        body_chunks: list[bytes] = []
        more_body = True
        while more_body:
            message = await receive()
            if message["type"] == "http.request":
                body_chunks.append(message.get("body", b""))
                more_body = message.get("more_body", False)
            else:
                # Mid-request disconnect (http.disconnect): the client is gone; stop
                # processing without sending anything (sending a receive-side message
                # back through send() would be a protocol error).
                return
        body = b"".join(body_chunks)

        # Parse the CSRF token from the buffered body (urlencoded form data).
        token = self._extract_csrf_token(body, scope)
        # Access the per-process token from the FastAPI app's state.
        app = scope.get("app")
        if app is None or not hasattr(app, "state") or not hasattr(app.state, "csrf_token"):
            await self._send_error(send, 500, "CSRF token not configured")
            return
        expected = app.state.csrf_token
        if not app.state.csrf_required:
            # CSRF disabled in config; pass through with replayed body.
            await self._app(scope, self._make_replay_receive(body), send)
            return

        # Same-origin check
        request = StarletteRequest(scope)
        origin = request.headers.get("origin")
        if origin is not None:
            host = request.url.hostname or "127.0.0.1"
            port = request.url.port
            expected_authority = (
                f"{host}:{port}"
                if port is not None and port != (443 if request.url.scheme == "https" else 80)
                else host
            )
            if origin not in (
                f"http://{expected_authority}",
                f"https://{expected_authority}",
            ):
                headers_map = dict(scope.get("headers") or [])
                is_htmx = headers_map.get(b"hx-request") == b"true"
                await self._send_error(send, 403, "cross-origin request blocked", is_htmx=is_htmx)
                return

        if token != expected:
            headers_map = dict(scope.get("headers") or [])
            is_htmx = headers_map.get(b"hx-request") == b"true"
            await self._send_error(send, 403, "invalid or missing CSRF token", is_htmx=is_htmx)
            return

        # Replace receive with a callable that re-emits the buffered body.
        await self._app(scope, self._make_replay_receive(body), send)

    def _make_replay_receive(self, body: bytes):  # type: ignore[no-untyped-def]
        """Return a receive callable that re-emits the buffered body once."""
        body_sent = False

        async def replay_receive() -> Message:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

        return replay_receive

    def _extract_csrf_token(self, body: bytes, scope: Scope) -> str | None:
        """Extract csrf_token from header, query string, or urlencoded form body.

        Header (``X-CSRF-Token``) wins. The query string is checked next because
        ``multipart/form-data`` bodies (PDF upload) cannot be parsed here — the
        middleware only buffers raw bytes — so the upload form carries the token in its
        action URL. Loopback-only, single-user (ADR-036): the token already appears in
        every rendered form, so the query-string channel exposes nothing new.
        """
        # Check X-CSRF-Token header first
        headers = dict(scope.get("headers", []))
        header_token = headers.get(b"x-csrf-token")
        if header_token is not None:
            return header_token.decode("utf-8")
        from urllib.parse import parse_qs

        # Multipart forms carry the token in the query string (see docstring).
        query_tokens = parse_qs(scope.get("query_string", b"").decode("utf-8")).get(
            "csrf_token", []
        )
        if query_tokens:
            return query_tokens[0]
        # Parse urlencoded form body
        try:
            parsed = parse_qs(body.decode("utf-8"))
            tokens = parsed.get("csrf_token", [])
            return tokens[0] if tokens else None
        except (UnicodeDecodeError, ValueError):
            return None

    async def _send_error(
        self, send: Send, status: int, message: str, *, is_htmx: bool = False
    ) -> None:
        if is_htmx:
            html_str = (
                '<div class="canvas-content">'
                '<div class="alert alert-error" style="border-left: 4px solid '
                'var(--color-danger, #f87171); padding: 1.25rem; margin-top: 1rem;">'
                '<div style="font-weight:600; font-size:1.05rem; margin-bottom:0.5rem;">'
                "🔒 Security Request Rejected</div>"
                f'<p style="margin-bottom:0.5rem;">{escape(message)}</p>'
                '<div style="margin-top:0.75rem; padding:0.75rem; '
                'background:var(--color-subtle, #0f172a); border-radius:8px; font-size:0.9rem;">'
                "<strong>💡 How to resolve:</strong> Refresh the page and resubmit."
                "</div></div></div>"
            )
            response_headers = [
                (b"content-type", b"text/html; charset=utf-8"),
                (b"hx-retarget", b"#main"),
                (b"hx-reswap", b"innerHTML"),
                (b"hx-reselect", b".canvas-content"),
            ]
        else:
            html_str = (
                '<!doctype html><html lang="en"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                "<title>paper-rag · Security Error</title>"
                '<link rel="stylesheet" href="/static/styles.css"></head>'
                '<body style="background:var(--color-bg, #0b0f19); '
                "color:var(--color-text, #e2e8f0); font-family:sans-serif; padding:2rem; "
                'display:flex; align-items:center; justify-content:center; min-height:80vh;">'
                '<div class="card" style="max-width:520px; width:100%; '
                "background:var(--color-surface, #141b2d); "
                "border-left:4px solid var(--color-danger, #f87171); border-radius:12px; "
                "padding:1.75rem; box-shadow:0 10px 30px rgba(0,0,0,0.5); "
                'border:1px solid var(--color-border, #1e293b);">'
                '<div style="display:flex; align-items:center; gap:0.5rem; margin-bottom:0.75rem;">'
                '<span style="background:rgba(239,68,68,0.15); color:var(--color-danger, #f87171); '
                "padding:0.2rem 0.6rem; border-radius:12px; font-size:0.75rem; font-weight:600; "
                'text-transform:uppercase; letter-spacing:0.05em;">Security</span>'
                "</div>"
                '<h2 style="margin-top:0; color:var(--color-text, #f87171); display:flex; '
                'align-items:center; gap:0.5rem; font-size:1.25rem;">'
                "🔒 Security Request Rejected</h2>"
                f'<p style="color:var(--color-text-muted, #94a3b8); margin-bottom:1rem; '
                f'font-size:0.95rem;">{escape(message)}</p>'
                '<div style="margin-top:1rem; padding:0.85rem; '
                "background:var(--color-subtle, #0f172a); "
                "border-radius:8px; font-size:0.88rem; "
                'border:1px solid var(--color-border, #1e293b);">'
                '<strong style="color:var(--color-accent, #60a5fa);">💡 How to resolve:</strong>'
                '<p style="margin-top:0.35rem; margin-bottom:0; color:var(--color-text, #cbd5e1);">'
                "Please refresh the page and resubmit your action. "
                "If uploading a file, verify the page was loaded directly from loopback.</p>"
                "</div>"
                '<div style="margin-top:1.5rem; display:flex; gap:0.75rem;">'
                '<a href="javascript:history.back()" class="button" '
                'style="display:inline-flex; align-items:center; gap:0.35rem;">← Go Back</a>'
                '<a href="/" class="button button-primary">Return to Workbench</a>'
                "</div>"
                "</div></body></html>"
            )
            response_headers = [
                (b"content-type", b"text/html; charset=utf-8"),
            ]
        body = html_str.encode("utf-8")
        response_headers.append((b"content-length", str(len(body)).encode("utf-8")))
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": response_headers,
            }
        )
        await send({"type": "http.response.body", "body": body})


def _make_embedder(model_name: str) -> Embedder:
    return SentenceTransformerEmbedder(model_name)


def _build_deps(
    config: AppConfig,
    *,
    project_dir: Path,
    client_factory: ClientFactory,
    env: Mapping[str, str],
    embedder: Embedder | None = None,
) -> GuiDeps:
    """Build ``GuiDeps`` from config + a caller-supplied client factory.

    Mirrors ``cli.py::Runtime`` wiring without importing provider clients (ADR-040). The
    ``client_factory`` is the only seam through which provider transports enter the GUI.
    ``env`` supplies the API-key values used for redaction parity with the CLI
    (``secret_values`` in ``ProviderRegistry``); it is never logged or persisted.
    """
    # S02B: one resolver for the whole app. Tests that build an AppConfig
    # directly (no file load) are anchored to the supplied project_dir here.
    if config.config_root is None:
        config.set_config_root(project_dir)
    resolved = config.resolved_paths
    config_root = config.config_root
    if config_root is None:  # defensive: set_config_root above establishes this invariant
        raise ConfigError("configuration has no canonical config root")
    dirs, files = storage.configured_app_owned_entries(config, config_root)
    findings = storage.audit(dirs + files)
    refusals = [finding.render() for finding in findings if finding.severity == "refuse"]
    if refusals:
        raise ConfigError("unsafe local storage: " + "; ".join(refusals))
    for finding in findings:
        logger.warning("storage warning: %s", finding.render())
    db_path = resolved.db
    chroma_path = resolved.chroma
    # S07/ADR-043: check_same_thread reverts to the safe default (True). Every request
    # now opens its own connection via GuiDeps.request_connection() -- there is no
    # longer a shared singleton for FastAPI's worker threads to race on.
    database = Database(
        db_path,
        private_parent=not config.path_is_external("db"),
    )
    database.migrate()
    with database.connection() as bootstrap_conn:
        ids = ensure_bootstrap(bootstrap_conn, config)
    project_id = str(ids["project_id"])

    selected_embedder = (
        embedder if embedder is not None else _make_embedder(config.retrieval.embedder)
    )
    private_chroma_parent = not config.path_is_external("chroma")
    # S07/ADR-043: no ChunkFtsIndex bound here. The long-lived connection it used to
    # wrap is gone; route handlers pass a request-scoped ChunkFtsIndex(conn) per call
    # via VectorStore.add_chunks(..., fts=...).
    store = VectorStore(
        chroma_path,
        selected_embedder,
        private_parent=private_chroma_parent,
    )
    statements_index = EmbeddingIndex(
        chroma_path,
        selected_embedder,
        STATEMENTS_COLLECTION,
        private_parent=private_chroma_parent,
    )
    cards_index = EmbeddingIndex(
        chroma_path,
        selected_embedder,
        TECHNIQUE_CARDS_COLLECTION,
        private_parent=private_chroma_parent,
    )

    engine = PolicyEngine(config)
    # S08: all request-scoped registries share the process-lifetime SDK transports,
    # their HTTP connection pools, and their per-provider/task backpressure gates.
    clients_by_config_hash: dict[str, Mapping[str, LLMProvider]] = {}
    clients_lock = Lock()

    def provider_factory(
        prompt_version: str, selected_config: AppConfig, conn: sqlite3.Connection
    ) -> ProviderRegistry:
        key = provider_clients_cache_key(selected_config)
        with clients_lock:
            cached_clients = clients_by_config_hash.get(key)
            if cached_clients is None:
                cached_clients = client_factory(selected_config)
                clients_by_config_hash[key] = cached_clients
            clients = cached_clients
        # Redaction parity with cli.py::Runtime.registry — the same secret values flow
        # into ProviderRegistry so provider errors/text are redacted before persistence.
        secret_values = [
            env.get(selected_config.api_key_env_for(name), "") for name in selected_config.providers
        ]
        return ProviderRegistry(
            selected_config,
            JobsRepo(conn),
            ProviderCallsRepo(conn),
            clients,
            project_id=project_id,
            prompt_version=prompt_version,
            secret_values=secret_values,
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
    env: Mapping[str, str],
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
        env=env,
        embedder=embedder,
    )
    app = create_app(deps)

    import uvicorn

    logger.info("starting paper-rag GUI on %s:%d (loopback only)", selected_host, selected_port)
    uvicorn.run(app, host=selected_host, port=selected_port, log_level="info")
