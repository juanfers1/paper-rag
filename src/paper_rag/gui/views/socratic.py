"""Socratic surface (F4): N1–N4 guarded tutoring with two-step cost preview.

GET  /socratic                  — list sessions.
GET  /socratic/start            — form to start a session (statement + progress + collection).
POST /socratic/start/preview    — cost preview for the N1 hint (no provider call).
POST /socratic/start            — confirmed: start_session() and render the session.
GET  /socratic/{session_id}     — session detail with turns + actions.
POST /socratic/{id}/hint/preview — cost preview for the next hint.
POST /socratic/{id}/hint        — confirmed: request_hint() and render the turn.
POST /socratic/{id}/unblock     — mark_unblocked() (no provider call; no preview needed).

The N1–N4 guard (ADR-026) is preserved byte-identical; the GUI only renders its output.
Guard-violation turns show the refusal and the violated checks.

S07/ADR-043: every handler that touches SQLite opens exactly one request-scoped
connection via ``deps.request_connection()`` -- spanning a leading read that decides
which collection/session a subsequent write applies to, the write itself, and any
trailing re-read used to render the response -- and threads it explicitly through
``_session_row``/``_validate_collection``/``deps.socratic_deps``. Every session lookup
by id uses ``SocraticSessionsRepo.get_for_project`` (never the unscoped ``get``), so a
guessed/forged cross-project session id fails closed as "not found."
"""

from __future__ import annotations

import sqlite3
from typing import cast

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from paper_rag.db import JobsRepo, SocraticSessionsRepo, SocraticTurnsRepo
from paper_rag.errors import ConfigError, PaperRagError, SocraticError
from paper_rag.gui.access import assert_collection_accessible, visible_collections
from paper_rag.gui.actions import describe_will_run, preview_generation
from paper_rag.gui.deps import GuiDeps
from paper_rag.providers import GenerationRequest, Message
from paper_rag.socratic import (
    HintLevel,
    list_hint_turns,
    mark_unblocked,
    request_hint,
    start_session,
)

router = APIRouter()


class SocraticStartForm(BaseModel):
    statement: str
    progress: str = ""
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


def _parse_start_form(
    statement: str, progress: str, collection: str, allow_private: str
) -> SocraticStartForm:
    coll = collection.strip() or None
    return SocraticStartForm(
        statement=statement.strip(),
        progress=progress.strip(),
        collection=coll,
        allow_private=allow_private in {"on", "true", "1"},
    )


def _validate_collection(
    deps: GuiDeps, collection: str | None, allow_private: bool, conn: sqlite3.Connection
) -> None:
    assert_collection_accessible(
        collection,
        config=deps.config,
        repo=deps.collections_repo(conn),
        allow_private=allow_private,
        project_id=deps.project_id,
    )


def _preview_request(form: SocraticStartForm) -> GenerationRequest:
    return GenerationRequest(
        task="proof_guidance",
        system="Socratic hint generation.",
        messages=[
            Message(
                role="user",
                content=f"Statement:\n{form.statement}\n\nProgress:\n{form.progress or '(none)'}",
            )
        ],
        metadata={"socratic_level": 1},
    )


def _get_session_or_raise(
    deps: GuiDeps, session_id: str, conn: sqlite3.Connection
) -> sqlite3.Row:
    """Project-scoped session lookup (S07/ADR-043): a session id from a different
    project fails closed exactly like a nonexistent one -- ``get_for_project``, never
    the unscoped ``get``."""
    session = SocraticSessionsRepo(conn).get_for_project(session_id, deps.project_id)
    if session is None:
        raise SocraticError(f"Socratic session not found: {session_id}")
    return session


def _session_row(deps: GuiDeps, session_id: str, conn: sqlite3.Connection) -> dict[str, object]:
    session = _get_session_or_raise(deps, session_id, conn)
    turns = list_hint_turns(
        session_id,
        sessions=SocraticSessionsRepo(conn),
        turns=SocraticTurnsRepo(conn),
        jobs=JobsRepo(conn),
    )
    return {
        "session_id": session_id,
        "status": str(session["status"]),
        "statement": str(session["statement"]),
        "progress": str(session["user_progress"] or ""),
        "collection": str(session["collection"] or "default"),
        "unlock_level": session["unlock_level"],
        "turns": [
            {
                "level": f"N{turn.level}",
                "hint_text": turn.hint_text,
                "refusal": turn.refusal,
                "guard_passed": turn.guard.passed,
                "violations": [
                    {"check": v.check, "detail": v.detail} for v in turn.guard.violations
                ],
                "context_ids": turn.context_ids,
                "job_id": turn.job_id,
            }
            for turn in turns
        ],
    }


@router.get("/socratic", response_class=HTMLResponse, include_in_schema=False)
def socratic_list(request: Request) -> HTMLResponse:
    deps = _deps(request)
    with deps.request_connection() as connection:
        rows = SocraticSessionsRepo(connection).list_all(project_id=deps.project_id)
        turns_repo = SocraticTurnsRepo(connection)
        sessions = [
            {
                "id": str(row["id"]),
                "status": str(row["status"]),
                "statement": str(row["statement"]),
                "collection": str(row["collection"] or "default"),
                "turns": len(turns_repo.list_for_session(str(row["id"]))),
                "unlock": f"N{row['unlock_level']}" if row["unlock_level"] is not None else "—",
            }
            for row in rows
        ]
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "socratic_list.html",
        {"title": "paper-rag · Socratic", "sessions": sessions},
    )


@router.get("/socratic/start", response_class=HTMLResponse, include_in_schema=False)
def socratic_start_form(request: Request, statement: str = "") -> HTMLResponse:
    deps = _deps(request)
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "socratic_start.html",
        {
            "title": "paper-rag · Socratic · Start",
            "collections": _picker_collections(deps, allow_private=False),
            "allow_private": False,
            "statement": statement.strip(),
        },
    )


@router.post("/socratic/start/preview", response_class=HTMLResponse, include_in_schema=False)
def socratic_start_preview(
    request: Request,
    statement: str = Form(...),
    progress: str = Form(""),
    collection: str = Form(""),
    allow_private: str = Form(""),
) -> HTMLResponse:
    deps = _deps(request)
    form = _parse_start_form(statement, progress, collection, allow_private)
    if not form.statement:
        return _render_start_error(request, deps, form, "Statement is required.")
    try:
        with deps.request_connection() as conn:
            _validate_collection(deps, form.collection, form.allow_private, conn)
    except ConfigError as exc:
        return _render_start_error(request, deps, form, str(exc))

    preview = preview_generation(
        "proof_guidance",
        _preview_request(form),
        config=deps.config,
        engine=deps.engine,
    )
    preview = preview.model_copy(
        update={
            "will_run": describe_will_run(
                "socratic start (N1 hint)",
                extra={"collection": form.collection or "default"},
            )
        }
    )
    templates = request.app.state.templates
    estimate_note = "Estimate is a lower bound; the hint prompt includes frozen retrieval context."
    return templates.TemplateResponse(
        request,
        "socratic_preview.html",
        {
            "title": "paper-rag · Socratic · Preview",
            "action": "start",
            "form": form.model_dump(),
            "preview": preview.model_dump(),
            "session_id": None,
            "estimate_note": estimate_note,
        },
    )


@router.post("/socratic/start", response_class=HTMLResponse, include_in_schema=False)
def socratic_start_confirm(
    request: Request,
    statement: str = Form(...),
    progress: str = Form(""),
    collection: str = Form(""),
    allow_private: str = Form(""),
    confirmed: str = Form(""),
) -> HTMLResponse:
    deps = _deps(request)
    form = _parse_start_form(statement, progress, collection, allow_private)
    if not form.statement:
        return _render_start_error(request, deps, form, "Statement is required.")
    if confirmed not in {"on", "true", "1"}:
        return _render_start_error(request, deps, form, "Confirmation is required to proceed.")
    try:
        with deps.request_connection() as conn:
            _validate_collection(deps, form.collection, form.allow_private, conn)
            socratic_deps = deps.socratic_deps(conn=conn, collection=form.collection)
            started = start_session(form.statement, form.progress, deps=socratic_deps)
            session = _session_row(deps, started.session_id, conn)
    except PaperRagError as exc:
        return _render_start_error(request, deps, form, str(exc))

    session["grounded"] = started.grounded
    session["gate_reason"] = started.gate.reason
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "socratic_session.html",
        {
            "title": f"paper-rag · Socratic · {started.session_id[:8]}",
            "session": session,
            "just_started": True,
        },
    )


@router.get("/socratic/{session_id}", response_class=HTMLResponse, include_in_schema=False)
def socratic_session(request: Request, session_id: str) -> HTMLResponse:
    deps = _deps(request)
    with deps.request_connection() as conn:
        session = _session_row(deps, session_id, conn)
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "socratic_session.html",
        {
            "title": f"paper-rag · Socratic · {session_id[:8]}",
            "session": session,
            "just_started": False,
        },
    )


@router.post(
    "/socratic/{session_id}/hint/preview", response_class=HTMLResponse, include_in_schema=False
)
def socratic_hint_preview(
    request: Request,
    session_id: str,
    confirmed: str = Form(""),
) -> HTMLResponse:
    deps = _deps(request)
    with deps.request_connection() as conn:
        session = _session_row(deps, session_id, conn)
    # Build a representative request for the next level
    turns = cast(list[dict[str, object]], session["turns"])
    next_level = max((int(str(t["level"]).removeprefix("N")) for t in turns), default=0) + 1
    preview_request = GenerationRequest(
        task="proof_guidance",
        system="Socratic hint generation.",
        messages=[
            Message(
                role="user",
                content=(
                    f"Statement:\n{session['statement']}\n\n"
                    f"Progress:\n{session['progress'] or '(none)'}"
                ),
            )
        ],
        metadata={"socratic_level": next_level},
    )
    preview = preview_generation(
        "proof_guidance",
        preview_request,
        config=deps.config,
        engine=deps.engine,
    )
    preview = preview.model_copy(
        update={"will_run": describe_will_run(f"socratic N{next_level} hint")}
    )
    templates = request.app.state.templates
    estimate_note = "Estimate is a lower bound; the hint prompt includes frozen retrieval context."
    return templates.TemplateResponse(
        request,
        "socratic_preview.html",
        {
            "title": "paper-rag · Socratic · Preview",
            "action": "hint",
            "form": {"statement": session["statement"], "progress": session["progress"]},
            "preview": preview.model_dump(),
            "session_id": session_id,
            "estimate_note": estimate_note,
        },
    )


@router.post("/socratic/{session_id}/hint", response_class=HTMLResponse, include_in_schema=False)
def socratic_hint_confirm(
    request: Request,
    session_id: str,
    confirmed: str = Form(""),
) -> HTMLResponse:
    deps = _deps(request)
    if confirmed not in {"on", "true", "1"}:
        with deps.request_connection() as conn:
            session = _session_row(deps, session_id, conn)
        templates = request.app.state.templates
        return templates.TemplateResponse(
            request,
            "socratic_session.html",
            {
                "title": f"paper-rag · Socratic · {session_id[:8]}",
                "session": session,
                "just_started": False,
                "error": "Confirmation is required to request a hint.",
            },
        )
    try:
        with deps.request_connection() as conn:
            socratic_session_row = _get_session_or_raise(deps, session_id, conn)
            collection = (
                str(socratic_session_row["collection"])
                if socratic_session_row["collection"] is not None
                else None
            )
            socratic_deps = deps.socratic_deps(conn=conn, collection=collection)
            request_hint(session_id, deps=socratic_deps)
            session_data = _session_row(deps, session_id, conn)
    except PaperRagError as exc:
        with deps.request_connection() as conn:
            session_data = _session_row(deps, session_id, conn)
        templates = request.app.state.templates
        return templates.TemplateResponse(
            request,
            "socratic_session.html",
            {
                "title": f"paper-rag · Socratic · {session_id[:8]}",
                "session": session_data,
                "just_started": False,
                "error": str(exc),
            },
        )
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "socratic_session.html",
        {
            "title": f"paper-rag · Socratic · {session_id[:8]}",
            "session": session_data,
            "just_started": False,
        },
    )


@router.post("/socratic/{session_id}/unblock", response_class=HTMLResponse, include_in_schema=False)
def socratic_unblock(
    request: Request,
    session_id: str,
    level: str = Form(...),
    note: str = Form(""),
) -> HTMLResponse:
    deps = _deps(request)
    try:
        parsed_level = _parse_level(level)
        with deps.request_connection() as conn:
            session = _get_session_or_raise(deps, session_id, conn)
            collection = str(session["collection"]) if session["collection"] is not None else None
            socratic_deps = deps.socratic_deps(conn=conn, collection=collection)
            mark_unblocked(session_id, parsed_level, deps=socratic_deps, note=note.strip() or None)
            session_data = _session_row(deps, session_id, conn)
    except PaperRagError as exc:
        with deps.request_connection() as conn:
            session_data = _session_row(deps, session_id, conn)
        templates = request.app.state.templates
        return templates.TemplateResponse(
            request,
            "socratic_session.html",
            {
                "title": f"paper-rag · Socratic · {session_id[:8]}",
                "session": session_data,
                "just_started": False,
                "error": str(exc),
            },
        )
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "socratic_session.html",
        {
            "title": f"paper-rag · Socratic · {session_id[:8]}",
            "session": session_data,
            "just_started": False,
        },
    )


def _parse_level(value: str) -> HintLevel:
    normalized = value.strip().upper().removeprefix("N")
    if normalized not in {"1", "2", "3", "4"}:
        raise SocraticError(f"hint level must be N1, N2, N3, or N4; got {value!r}")
    return int(normalized)  # type: ignore[return-value]


def _render_start_error(
    request: Request,
    deps: GuiDeps,
    form: SocraticStartForm,
    error: str,
) -> HTMLResponse:
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "socratic_start.html",
        {
            "title": "paper-rag · Socratic · Start",
            "collections": _picker_collections(deps, allow_private=form.allow_private),
            "allow_private": form.allow_private,
            "error": error,
            "statement": form.statement,
            "progress": form.progress,
            "selected_collection": form.collection,
        },
    )
