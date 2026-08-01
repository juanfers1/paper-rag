"""Outer ASGI containment layer for untrusted PDF ingestion (S01, Sol amendment 3).

Sol's P1 on PR #14: the per-route gate in ``gui/views/browse.py::upload_paper``
could not satisfy S01's "zero body bytes before refusal" boundary. Two independent
reasons:

1. ``upload_paper`` receives an injected ``UploadFile``, so FastAPI's multipart
   parser must consume and spool the upload before the handler body runs.
2. ``CsrfMiddleware`` reads and joins the **entire** POST body before dispatching
   to any route at all.

The refusal therefore has to live above both. :class:`PdfContainmentMiddleware` is
installed as the outermost user middleware, so for a disabled-capability upload it
returns without ever awaiting ``receive()`` or calling the inner app.

**Why the middleware owns its response.** An outer user middleware sits *above*
Starlette's ``ExceptionMiddleware``/``ServerErrorMiddleware``, so raising
``CapabilityDisabled`` here would surface as a 500 rather than the intended
refusal card. The middleware therefore catches the disabled result itself and
writes the correct HTMX or full-page response directly to ``send``.

The config is injected into the constructor rather than read from
``scope["app"].state``: the gate value must be frozen at wiring time and must not
depend on the inner app having been reached.
"""

from __future__ import annotations

from html import escape

from starlette.types import ASGIApp, Receive, Scope, Send

from paper_rag.config import AppConfig
from paper_rag.domain.capabilities import CapabilityDisabled, assert_pdf_ingestion_allowed

# Route(s) whose request bodies are untrusted PDF uploads. Matched on the raw ASGI
# path before routing exists, so it is stated once here and asserted against the
# real router in the containment tests (a renamed route must fail that test rather
# than silently un-gate the upload).
PDF_UPLOAD_PATHS = frozenset({"/papers/upload"})

_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH"})


def _htmx_refusal_html(message: str) -> str:
    """Inner canvas fragment only — never nest a second ``#main`` landmark."""
    return (
        '<div class="canvas-content">'
        '<div class="alert alert-error" style="border-left: 4px solid '
        'var(--color-danger, #f87171); padding: 1.25rem; margin-top: 1rem;">'
        '<div style="font-weight:600; font-size:1.05rem; margin-bottom:0.5rem;">'
        "🔒 Capability containment-disabled</div>"
        f'<p style="margin-bottom:0.5rem;">{escape(message)}</p>'
        '<div style="margin-top:0.75rem; padding:0.75rem; '
        'background:var(--color-subtle, #0f172a); border-radius:8px; font-size:0.9rem;">'
        "<strong>💡 How to resolve:</strong> PDF ingestion stays refused until the S01 "
        "exit chain passes and a reviewed change lifts the gate. No part of the upload "
        "was read from the network."
        "</div></div></div>"
    )


def _page_refusal_html(message: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>paper-rag · Capability containment-disabled</title>"
        '<link rel="stylesheet" href="/static/styles.css"></head>'
        '<body style="background:var(--color-bg, #0b0f19); '
        "color:var(--color-text, #e2e8f0); font-family:sans-serif; padding:2rem; "
        'display:flex; align-items:center; justify-content:center; min-height:80vh;">'
        '<div class="card" style="max-width:520px; width:100%; '
        "background:var(--color-surface, #141b2d); "
        "border-left:4px solid var(--color-danger, #f87171); border-radius:12px; "
        "padding:1.75rem; box-shadow:0 10px 30px rgba(0,0,0,0.5); "
        'border:1px solid var(--color-border, #1e293b);">'
        '<div style="font-weight:600; font-size:1.05rem; margin-bottom:0.75rem;">'
        "🔒 Capability containment-disabled</div>"
        f'<p style="margin-bottom:0.75rem;">{escape(message)}</p>'
        '<p style="font-size:0.9rem; opacity:0.85;">No part of the upload was read '
        "from the network. PDF ingestion stays refused until the S01 exit chain "
        "passes and a reviewed change lifts the gate.</p>"
        '<p style="margin-top:1rem;"><a href="/papers">← Back to papers</a></p>'
        "</div></body></html>"
    )


class PdfContainmentMiddleware:
    """Refuse disabled PDF uploads before a single body byte is received.

    Installed as the **outermost** user middleware (added after ``CsrfMiddleware``,
    which Starlette places further in). On the refusal path this coroutine never
    awaits ``receive`` and never awaits ``self._app``, which is precisely what the
    adversarial test instruments.
    """

    def __init__(self, app: ASGIApp, *, config: AppConfig) -> None:
        self._app = app
        self._config = config

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return
        if scope.get("method") not in _UNSAFE_METHODS:
            await self._app(scope, receive, send)
            return
        if scope.get("path") not in PDF_UPLOAD_PATHS:
            await self._app(scope, receive, send)
            return

        try:
            assert_pdf_ingestion_allowed(self._config)
        except CapabilityDisabled as exc:
            # Own the response: an outer middleware is above the exception handlers,
            # so re-raising would become a 500 instead of this refusal card.
            headers_map = dict(scope.get("headers") or [])
            is_htmx = headers_map.get(b"hx-request") == b"true"
            await self._send_refusal(send, str(exc), is_htmx=is_htmx)
            return

        await self._app(scope, receive, send)

    async def _send_refusal(self, send: Send, message: str, *, is_htmx: bool) -> None:
        if is_htmx:
            body = _htmx_refusal_html(message).encode("utf-8")
            headers = [
                (b"content-type", b"text/html; charset=utf-8"),
                (b"hx-retarget", b"#main"),
                (b"hx-reswap", b"innerHTML"),
                (b"hx-reselect", b".canvas-content"),
            ]
        else:
            body = _page_refusal_html(message).encode("utf-8")
            headers = [(b"content-type", b"text/html; charset=utf-8")]
        headers.append((b"content-length", str(len(body)).encode("ascii")))
        # 403 Forbidden: the capability is refused, and that is the designed
        # outcome rather than a failure, so not 500.
        #
        # Deliberately *not* a claim that the request is authenticated or
        # CSRF-valid: this layer runs above CsrfMiddleware and before any body is
        # read, so neither check has executed when this response is written. The
        # refusal is decided purely by method + path + capability state.
        await send({"type": "http.response.start", "status": 403, "headers": headers})
        await send({"type": "http.response.body", "body": body, "more_body": False})
