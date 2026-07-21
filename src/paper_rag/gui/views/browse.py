"""Read-only browse routes (F1): overview, papers, collections, telemetry.

Every handler is a pure GET over existing repos/renderers — no provider calls, no engine
steps, no writes (ADR-039). The collection listing already applies the ADR-037 visibility
gate; F2 adds the ``?include_private`` opt-in toggle and the per-query accessibility check.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from paper_rag.db import (
    CompilerRunsRepo,
    FormalizationSessionsRepo,
    JobsRepo,
    ProviderCallsRepo,
    SocraticSessionsRepo,
    SocraticTurnsRepo,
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


@router.get("/papers", response_class=HTMLResponse, include_in_schema=False)
def papers(request: Request) -> HTMLResponse:
    deps = _deps(request)
    paper_rows = deps.store.list_papers()
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "papers.html",
        {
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
        },
    )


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
