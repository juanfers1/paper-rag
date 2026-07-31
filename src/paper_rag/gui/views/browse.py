"""Browse routes (F1): overview, papers, collections, telemetry — plus PDF upload.

Every GET handler is a pure read over existing repos/renderers — no provider calls, no
engine steps, no writes (ADR-039). The collection listing already applies the ADR-037
visibility gate; F2 adds the ``?include_private`` opt-in toggle and the per-query
accessibility check.

The single write route, ``POST /papers/upload``, mirrors the CLI ``add-pdf`` command:
it saves the uploaded PDF under ``paths.raw_pdfs`` and indexes it with the local
embedder (``ingest_pdf`` → ``chunk_paper`` → ``store.add_chunks`` → source-document
upsert). No provider call is involved, so the ADR-039 preview→confirm flow does not
apply; being state-changing, it is a POST guarded by the CSRF middleware.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from paper_rag.core import chunk_paper, ingest_pdf
from paper_rag.domain.capabilities import assert_pdf_ingestion_allowed
from paper_rag.errors import PaperRagError
from paper_rag.db import (
    CompilerRunsRepo,
    FormalizationSessionsRepo,
    JobsRepo,
    ProviderCallsRepo,
    SocraticSessionsRepo,
    SocraticTurnsRepo,
    SourceDocumentsRepo,
)
from paper_rag.formalization import render_formalization_report
from paper_rag.gui.access import visible_collections
from paper_rag.gui.deps import GuiDeps
from paper_rag.socratic import render_socratic_report

router = APIRouter()


def _deps(request: Request) -> GuiDeps:
    deps: GuiDeps = request.app.state.deps
    return deps


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def overview(request: Request) -> HTMLResponse:
    deps = _deps(request)
    connection = deps.database.connect()
    socratic_sessions = SocraticSessionsRepo(connection).list_all(project_id=deps.project_id)
    formalization_sessions = FormalizationSessionsRepo(connection).list_all(
        project_id=deps.project_id
    )
    papers = deps.store.list_papers()
    collections = visible_collections(deps.config)
    recent_socratic = [
        {
            "id": str(row["id"]),
            "status": str(row["status"]),
            "statement": str(row["statement"]),
            "collection": str(row["collection"] or "default"),
        }
        for row in socratic_sessions[-5:]
    ]
    recent_formalization = [
        {
            "id": str(row["id"]),
            "status": str(row["status"]),
            "statement": str(row["statement_text"]),
            "collection": str(row["collection"] or "default"),
        }
        for row in formalization_sessions[-5:]
    ]
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "title": "paper-rag · Overview",
            "enable_socratic": deps.config.gui.enable_socratic,
            "enable_formalize": deps.config.gui.enable_formalize,
            "paper_count": len(papers),
            "collection_count": len(collections),
            "socratic_count": len(socratic_sessions),
            "formalization_count": len(formalization_sessions),
            "recent_socratic": recent_socratic,
            "recent_formalization": recent_formalization,
        },
    )


def _papers_context(deps: GuiDeps, *, error: str | None = None) -> dict[str, Any]:
    """Template context for the papers listing; ``error`` renders an alert banner."""
    paper_rows = deps.store.list_papers()
    context: dict[str, Any] = {
        "title": "paper-rag · Papers",
        "papers": [
            {
                "paper_id": paper.paper_id,
                "title": paper.title,
                "authors": ", ".join(paper.authors) or "unknown authors",
                "chunks": paper.chunks,
            }
            for paper in paper_rows
        ],
    }
    if error is not None:
        context["error"] = error
    return context


@router.get("/papers", response_class=HTMLResponse, include_in_schema=False)
def papers(request: Request) -> HTMLResponse:
    deps = _deps(request)
    templates = request.app.state.templates
    return templates.TemplateResponse(request, "papers.html", _papers_context(deps))


@router.post("/papers/upload", response_class=HTMLResponse, include_in_schema=False)
def upload_paper(request: Request, file: Annotated[UploadFile, File(...)]) -> Response:
    """Ingest an uploaded PDF into the local store (mirrors CLI ``add-pdf``).

    Local-only indexing: PDF parse + chunk + local embedder; no provider call, so no
    cost preview is required. The CSRF token travels in the action URL's query string
    because the pure-ASGI middleware cannot parse multipart bodies. On success the
    boosted form follows a 303 back to /papers; invalid input re-renders the listing
    with an error banner (works with and without htmx).
    """
    deps = _deps(request)
    templates = request.app.state.templates
    filename = Path(file.filename or "").name
    if not filename or not filename.lower().endswith(".pdf"):
        return templates.TemplateResponse(
            request,
            "papers.html",
            _papers_context(deps, error=f"only PDF uploads are supported (got '{file.filename}')"),
        )
    # S01 containment: refuse untrusted PDF ingestion before any body buffering
    # or parser invocation. Runs after the suffix check but before file.file.read().
    try:
        assert_pdf_ingestion_allowed(deps.config)
    except PaperRagError as exc:
        return templates.TemplateResponse(
            request,
            "papers.html",
            _papers_context(deps, error=str(exc)),
        )
    raw_dir = deps.config.paths.raw_pdfs
    raw_dir.mkdir(parents=True, exist_ok=True)
    target = raw_dir / filename
    target.write_bytes(file.file.read())
    try:
        paper = ingest_pdf(target)
        chunks = chunk_paper(paper, deps.config.chunking)
        deps.store.add_chunks(chunks)
    except Exception as exc:  # unreadable/corrupt PDF: fail with a visible banner
        target.unlink(missing_ok=True)
        return templates.TemplateResponse(
            request,
            "papers.html",
            _papers_context(deps, error=f"could not ingest '{filename}': {exc}"),
        )
    collection_row = deps.collections_repo().get_by_name("default")
    if collection_row is not None:
        SourceDocumentsRepo(deps.database.connect()).upsert(
            collection_id=str(collection_row["id"]),
            external_id=paper.id,
            title=paper.title,
            content_hash=paper.content_hash,
            metadata={
                "authors": paper.authors,
                "source_path": str(paper.source_path),
                "num_chunks": len(chunks),
                "page_count": paper.page_count,
            },
        )
    return RedirectResponse(url="/papers", status_code=303)


@router.get("/collections", response_class=HTMLResponse, include_in_schema=False)
def collections(
    request: Request,
    include_private: bool = False,
) -> HTMLResponse:
    deps = _deps(request)
    names = visible_collections(deps.config, include_private=include_private)
    rows = [
        {
            "name": name,
            "visibility": deps.config.collections[name].visibility,
        }
        for name in names
    ]
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "collections.html",
        {
            "title": "paper-rag · Collections",
            "collections": rows,
            "include_private": include_private,
        },
    )


@router.get("/telemetry", response_class=HTMLResponse, include_in_schema=False)
def telemetry(request: Request) -> HTMLResponse:
    deps = _deps(request)
    connection = deps.database.connect()
    socratic_report = render_socratic_report(
        sessions=SocraticSessionsRepo(connection),
        turns=SocraticTurnsRepo(connection),
        calls=ProviderCallsRepo(connection),
    )
    formalization_report = render_formalization_report(
        sessions=FormalizationSessionsRepo(connection),
        jobs=JobsRepo(connection),
        compiler_runs=CompilerRunsRepo(connection),
    )
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "telemetry.html",
        {
            "title": "paper-rag · Telemetry",
            "socratic_report": socratic_report,
            "formalization_report": formalization_report,
            "enable_socratic": deps.config.gui.enable_socratic,
            "enable_formalize": deps.config.gui.enable_formalize,
        },
    )
