"""Ask surface (F3, ADR-038 + ADR-039): query-mode selection + two-step cost preview.

GET  /ask           — form with mode (baseline/fusion) + collection pickers.
POST /ask/preview   — build a CostPreview without any provider call; render the confirm step.
POST /ask           — confirmed: call ask() and render Answer | AbstentionAnswer + sources.

The collection picker applies the ADR-037 gate: private collections require an explicit
opt-in checkbox. ``assert_collection_accessible`` is checked on both preview and confirm to
defend against a stale form.
"""

from __future__ import annotations

import sqlite3
from typing import Literal

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from paper_rag.core import AbstentionAnswer, Answer, ask
from paper_rag.errors import ConfigError, PaperRagError
from paper_rag.gui.access import assert_collection_accessible, visible_collections
from paper_rag.gui.actions import describe_will_run, preview_generation
from paper_rag.gui.deps import GuiDeps
from paper_rag.providers import GenerationRequest, Message

router = APIRouter()

AskMode = Literal["baseline", "fusion"]


class AskForm(BaseModel):
    question: str
    mode: AskMode = "baseline"
    collection: str | None = None
    allow_private: bool = False


def _deps(request: Request) -> GuiDeps:
    deps: GuiDeps = request.app.state.deps
    return deps


def _picker_collections(deps: GuiDeps, *, allow_private: bool) -> list[dict[str, str]]:
    names = visible_collections(deps.config, include_private=allow_private)
    return [
        {"name": name, "visibility": deps.config.collections[name].visibility} for name in names
    ]


def _parse_form(question: str, mode: str, collection: str, allow_private: str) -> AskForm:
    coll = collection.strip() or "default"
    selected_mode: AskMode = "baseline"
    if mode == "fusion":
        selected_mode = "fusion"
    return AskForm(
        question=question.strip(),
        mode=selected_mode,
        collection=coll,
        allow_private=allow_private in {"on", "true", "1"},
    )


def _validate_collection(deps: GuiDeps, form: AskForm, conn: sqlite3.Connection) -> None:
    assert_collection_accessible(
        form.collection,
        config=deps.config,
        repo=deps.collections_repo(conn),
        allow_private=form.allow_private,
        project_id=deps.project_id,
    )


def _preview_request(form: AskForm) -> GenerationRequest:
    """A representative request for cost estimation; before retrieval the context is unknown."""
    return GenerationRequest(
        task="ask",
        system=(
            "Answer only from the supplied paper excerpts. Cite supporting excerpts "
            "with bracketed source numbers such as [1]."
        ),
        messages=[Message(role="user", content=form.question)],
        metadata={"retrieval_mode": form.mode},
    )


@router.get("/ask", response_class=HTMLResponse, include_in_schema=False)
def ask_form(request: Request, question: str = "") -> HTMLResponse:
    deps = _deps(request)
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "ask_form.html",
        {
            "title": "paper-rag · Ask",
            "collections": _picker_collections(deps, allow_private=False),
            "default_mode": deps.config.retrieval.mode,
            "allow_private": False,
            "question": question.strip(),
        },
    )


@router.post("/ask/preview", response_class=HTMLResponse, include_in_schema=False)
def ask_preview(
    request: Request,
    question: str = Form(...),
    mode: str = Form(...),
    collection: str = Form(""),
    allow_private: str = Form(""),
) -> HTMLResponse:
    deps = _deps(request)
    form = _parse_form(question, mode, collection, allow_private)
    if not form.question:
        return _render_form_error(request, deps, form, "Question is required.")
    try:
        with deps.request_connection() as conn:
            _validate_collection(deps, form, conn)
    except ConfigError as exc:
        return _render_form_error(request, deps, form, str(exc))

    preview = preview_generation(
        "ask",
        _preview_request(form),
        config=deps.config,
        engine=deps.engine,
    )
    preview = preview.model_copy(
        update={
            "will_run": describe_will_run(
                f"ask ({form.mode})",
                extra={"collection": form.collection or "default"},
            )
        }
    )
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "ask_preview.html",
        {
            "title": "paper-rag · Ask · Preview",
            "form": form.model_dump(),
            "preview": preview.model_dump(),
            "estimate_note": "Estimate is a lower bound; final cost includes retrieval context.",
        },
    )


@router.post("/ask", response_class=HTMLResponse, include_in_schema=False)
def ask_confirm(
    request: Request,
    question: str = Form(...),
    mode: str = Form(...),
    collection: str = Form(""),
    allow_private: str = Form(""),
    confirmed: str = Form(""),
) -> HTMLResponse:
    deps = _deps(request)
    form = _parse_form(question, mode, collection, allow_private)
    if not form.question:
        return _render_form_error(request, deps, form, "Question is required.")
    if confirmed not in {"on", "true", "1"}:
        return _render_form_error(request, deps, form, "Confirmation is required to proceed.")
    try:
        with deps.request_connection() as conn:
            _validate_collection(deps, form, conn)
            ask_deps = deps.ask_deps(conn=conn, collection=form.collection, mode=form.mode)
            result = ask(form.question, deps=ask_deps)
    except PaperRagError as exc:
        return _render_form_error(request, deps, form, str(exc))

    templates = request.app.state.templates
    if isinstance(result, AbstentionAnswer):
        return templates.TemplateResponse(
            request,
            "ask_result.html",
            {
                "title": "paper-rag · Ask · Abstained",
                "abstained": True,
                "question": form.question,
                "text": result.text,
                "sources": [],
                "job_id": result.job_id,
                "gate_decision": result.gate_decision,
                "mode": form.mode,
                "collection": form.collection or "default",
            },
        )
    assert isinstance(result, Answer)
    return templates.TemplateResponse(
        request,
        "ask_result.html",
        {
            "title": "paper-rag · Ask · Answer",
            "abstained": False,
            "question": form.question,
            "text": result.text,
            "sources": [
                {
                    "paper_id": s.paper_id,
                    "title": s.title,
                    "authors": ", ".join(s.authors) or "unknown authors",
                    "chunk_ids": s.chunk_ids,
                }
                for s in result.sources
            ],
            "record_id": result.record_id,
            "requested_model_id": result.requested_model_id,
            "effective_model_id": result.effective_model_id,
            "mode": form.mode,
            "collection": form.collection or "default",
        },
    )


def _render_form_error(
    request: Request,
    deps: GuiDeps,
    form: AskForm,
    error: str,
) -> HTMLResponse:
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "ask_form.html",
        {
            "title": "paper-rag · Ask",
            "collections": _picker_collections(deps, allow_private=form.allow_private),
            "default_mode": form.mode,
            "allow_private": form.allow_private,
            "error": error,
            "question": form.question,
            "selected_collection": form.collection,
        },
    )
