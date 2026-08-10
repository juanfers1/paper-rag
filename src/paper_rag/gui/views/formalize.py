"""Formalization surface (F5): statement formalization with ADR-034 mandatory confirm.

GET  /formalize                   — list sessions.
GET  /formalize/start             — form to start a session.
POST /formalize/start/preview     — cost preview for the interpretation proposal.
POST /formalize/start             — confirmed: start_formalization() (proposes interpretation).
GET  /formalize/{session_id}      — session detail with state + interpretation + statement.
POST /formalize/{id}/confirm      — confirm_interpretation() (ADR-034 mandatory; optional edit).
POST /formalize/{id}/generate/preview  — cost preview for statement generation.
POST /formalize/{id}/generate     — confirmed: generate_statement() (sorry-bodied).
POST /formalize/{id}/elaborate    — elaborate_statement() via lean_compiler(); fails closed
                                    when lean_project_dir is unset (asserted in tests).

The mandatory ADR-034 interpretation confirmation is preserved byte-identical; the GUI
only surfaces it. Each model-call step goes through the preview→confirm flow (ADR-039).

S07/ADR-043: every handler that touches SQLite opens exactly one request-scoped
connection via ``deps.request_connection()`` and threads it through every helper,
``deps.formalization_deps``, and any trailing re-read; ``/formalize/{id}/search`` is
the most complex route (session lookup -> formalization_deps -> provider_factory() ->
ProofSearchEngine.search() -> persist_proof_search_result() -> final re-read) and one
connection spans all of it, start to finish. Every session lookup by id uses
``FormalizationSessionsRepo.get_for_project`` (never the unscoped ``get``), so a
guessed/forged cross-project session id fails closed as "not found."
"""

from __future__ import annotations

import json
import sqlite3
from typing import cast

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from paper_rag.db import CompilerRunsRepo, FormalizationSessionsRepo
from paper_rag.errors import ConfigError, FormalizationError, PaperRagError
from paper_rag.formalization import (
    NormalizedInterpretation,
    confirm_interpretation,
    elaborate_statement,
    generate_statement,
    start_formalization,
)
from paper_rag.formalization.engine import persist_proof_search_result
from paper_rag.gui.access import assert_collection_accessible, visible_collections
from paper_rag.gui.actions import describe_will_run, preview_generation
from paper_rag.gui.deps import GuiDeps
from paper_rag.providers import GenerationRequest, Message

router = APIRouter()


class FormalizeStartForm(BaseModel):
    statement: str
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


def _parse_start_form(statement: str, collection: str, allow_private: str) -> FormalizeStartForm:
    coll = collection.strip() or "default"
    return FormalizeStartForm(
        statement=statement.strip(),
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


def _preview_request(form: FormalizeStartForm) -> GenerationRequest:
    return GenerationRequest(
        task="formalization",
        system="Normalize the informal mathematical statement.",
        messages=[Message(role="user", content=form.statement)],
        metadata={"formalization_step": "interpretation"},
    )


def _get_session_or_raise(deps: GuiDeps, session_id: str, conn: sqlite3.Connection) -> sqlite3.Row:
    """Project-scoped session lookup (S07/ADR-043): a session id from a different
    project fails closed exactly like a nonexistent one -- ``get_for_project``, never
    the unscoped ``get``."""
    session = FormalizationSessionsRepo(conn).get_for_project(session_id, deps.project_id)
    if session is None:
        raise FormalizationError(f"formalization session not found: {session_id}")
    return session


def _session_row(deps: GuiDeps, session_id: str, conn: sqlite3.Connection) -> dict[str, object]:
    session = _get_session_or_raise(deps, session_id, conn)
    interpretation_json = (
        str(session["interpretation_json"]) if session["interpretation_json"] else None
    )
    interpretation = None
    if interpretation_json:
        interpretation = NormalizedInterpretation.model_validate_json(
            interpretation_json
        ).model_dump()
    generated_json = (
        str(session["generated_statement_json"]) if session["generated_statement_json"] else None
    )
    generated_statement = None
    if generated_json:
        parsed = json.loads(generated_json)
        generated_statement = {"lean_source": str(parsed["lean_source"])}
    runs = CompilerRunsRepo(conn).list_for_session(session_id)
    return {
        "session_id": session_id,
        "status": str(session["status"]),
        "statement_text": str(session["statement_text"]),
        "collection": str(session["collection"] or "default"),
        "interpretation": interpretation,
        "generated_statement": generated_statement,
        "toolchain_id": str(session["toolchain_id"]) if session["toolchain_id"] else None,
        "error_code": str(session["error_code"]) if session["error_code"] else None,
        "error_message": str(session["error_message"]) if session["error_message"] else None,
        "compiler_runs": [
            {
                "id": str(run["id"]),
                "job_id": str(run["job_id"]),
                "exit_code": str(run["exit_code"]),
                "timed_out": bool(run["timed_out"]),
                "target_declaration_exists": bool(run["target_declaration_exists"]),
                "duration_ms": str(run["duration_ms"]),
            }
            for run in runs
        ],
    }


@router.get("/formalize", response_class=HTMLResponse, include_in_schema=False)
def formalize_list(request: Request) -> HTMLResponse:
    deps = _deps(request)
    with deps.request_connection() as connection:
        rows = FormalizationSessionsRepo(connection).list_all(project_id=deps.project_id)
        sessions = [
            {
                "id": str(row["id"]),
                "status": str(row["status"]),
                "statement": str(row["statement_text"]),
                "collection": str(row["collection"] or "default"),
            }
            for row in rows
        ]
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "formalize_list.html",
        {"title": "paper-rag · Formalize", "sessions": sessions},
    )


@router.get("/formalize/start", response_class=HTMLResponse, include_in_schema=False)
def formalize_start_form(request: Request, statement: str = "") -> HTMLResponse:
    deps = _deps(request)
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "formalize_start.html",
        {
            "title": "paper-rag · Formalize · Start",
            "collections": _picker_collections(deps, allow_private=False),
            "allow_private": False,
            "statement": statement.strip(),
        },
    )


@router.post("/formalize/start/preview", response_class=HTMLResponse, include_in_schema=False)
def formalize_start_preview(
    request: Request,
    statement: str = Form(...),
    collection: str = Form(""),
    allow_private: str = Form(""),
) -> HTMLResponse:
    deps = _deps(request)
    form = _parse_start_form(statement, collection, allow_private)
    if not form.statement:
        return _render_start_error(request, deps, form, "Statement is required.")
    try:
        with deps.request_connection() as conn:
            _validate_collection(deps, form.collection, form.allow_private, conn)
    except ConfigError as exc:
        return _render_start_error(request, deps, form, str(exc))

    preview = preview_generation(
        "formalization",
        _preview_request(form),
        config=deps.config,
        engine=deps.engine,
    )
    preview = preview.model_copy(
        update={
            "will_run": describe_will_run(
                "formalization start (interpretation proposal)",
                extra={"collection": form.collection or "default"},
            )
        }
    )
    templates = request.app.state.templates
    estimate_note = (
        "Estimate is a lower bound. The interpretation step is the first of two model "
        "calls per session; statement generation is previewed separately."
    )
    return templates.TemplateResponse(
        request,
        "formalize_preview.html",
        {
            "title": "paper-rag · Formalize · Preview",
            "action": "start",
            "form": form.model_dump(),
            "preview": preview.model_dump(),
            "session_id": None,
            "estimate_note": estimate_note,
        },
    )


@router.post("/formalize/start", response_class=HTMLResponse, include_in_schema=False)
def formalize_start_confirm(
    request: Request,
    statement: str = Form(...),
    collection: str = Form(""),
    allow_private: str = Form(""),
    confirmed: str = Form(""),
) -> HTMLResponse:
    deps = _deps(request)
    form = _parse_start_form(statement, collection, allow_private)
    if not form.statement:
        return _render_start_error(request, deps, form, "Statement is required.")
    if confirmed not in {"on", "true", "1"}:
        return _render_start_error(request, deps, form, "Confirmation is required to proceed.")
    try:
        with deps.request_connection() as conn:
            _validate_collection(deps, form.collection, form.allow_private, conn)
            form_deps = deps.formalization_deps(conn=conn, collection=form.collection)
            step = start_formalization(form.statement, deps=form_deps)
            session = _session_row(deps, step.session_id, conn)
    except PaperRagError as exc:
        return _render_start_error(request, deps, form, str(exc))

    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "formalize_session.html",
        {
            "title": f"paper-rag · Formalize · {step.session_id[:8]}",
            "session": session,
            "just_started": True,
        },
    )


@router.get("/formalize/{session_id}", response_class=HTMLResponse, include_in_schema=False)
def formalize_session(request: Request, session_id: str) -> HTMLResponse:
    deps = _deps(request)
    with deps.request_connection() as conn:
        session = _session_row(deps, session_id, conn)
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "formalize_session.html",
        {
            "title": f"paper-rag · Formalize · {session_id[:8]}",
            "session": session,
            "just_started": False,
        },
    )


@router.post(
    "/formalize/{session_id}/confirm", response_class=HTMLResponse, include_in_schema=False
)
def formalize_confirm(
    request: Request,
    session_id: str,
    edit_json: str = Form(""),
) -> HTMLResponse:
    """ADR-034: explicit confirmation is mandatory. Optional edit JSON overrides."""
    deps = _deps(request)
    try:
        with deps.request_connection() as conn:
            session = _get_session_or_raise(deps, session_id, conn)
            collection = str(session["collection"]) if session["collection"] is not None else None
            form_deps = deps.formalization_deps(conn=conn, collection=collection)
            edited: NormalizedInterpretation | None = None
            if edit_json.strip():
                try:
                    edited = NormalizedInterpretation.model_validate_json(edit_json.strip())
                except ValueError as exc:
                    raise FormalizationError(f"invalid interpretation edit JSON: {exc}") from exc
            confirm_interpretation(session_id, deps=form_deps, edited=edited)
            session_data = _session_row(deps, session_id, conn)
    except PaperRagError as exc:
        with deps.request_connection() as conn:
            session_data = _session_row(deps, session_id, conn)
        templates = request.app.state.templates
        return templates.TemplateResponse(
            request,
            "formalize_session.html",
            {
                "title": f"paper-rag · Formalize · {session_id[:8]}",
                "session": session_data,
                "just_started": False,
                "error": str(exc),
            },
        )
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "formalize_session.html",
        {
            "title": f"paper-rag · Formalize · {session_id[:8]}",
            "session": session_data,
            "just_started": False,
        },
    )


@router.post(
    "/formalize/{session_id}/generate/preview",
    response_class=HTMLResponse,
    include_in_schema=False,
)
def formalize_generate_preview(
    request: Request,
    session_id: str,
) -> HTMLResponse:
    deps = _deps(request)
    with deps.request_connection() as conn:
        session = _session_row(deps, session_id, conn)
    interpretation = cast(dict[str, object], session["interpretation"])
    statement_text = str(session["statement_text"])
    interpretation_json = json.dumps(interpretation, default=str)
    preview_request = GenerationRequest(
        task="formalization",
        system="Generate a sorry-bodied Lean statement from the interpretation.",
        messages=[
            Message(
                role="user",
                content=f"Statement:\n{statement_text}\n\nInterpretation:\n{interpretation_json}",
            )
        ],
        metadata={"formalization_step": "statement_generation"},
    )
    preview = preview_generation(
        "formalization",
        preview_request,
        config=deps.config,
        engine=deps.engine,
    )
    preview = preview.model_copy(
        update={"will_run": describe_will_run("formalization generate (Lean statement)")}
    )
    templates = request.app.state.templates
    estimate_note = (
        "Estimate is a lower bound. The sorry-bodied statement is then elaborated by "
        "the F3 sandbox (no model call; Lean subprocess only)."
    )
    return templates.TemplateResponse(
        request,
        "formalize_preview.html",
        {
            "title": "paper-rag · Formalize · Preview",
            "action": "generate",
            "form": {"statement": statement_text},
            "preview": preview.model_dump(),
            "session_id": session_id,
            "estimate_note": estimate_note,
        },
    )


@router.post(
    "/formalize/{session_id}/generate", response_class=HTMLResponse, include_in_schema=False
)
def formalize_generate_confirm(
    request: Request,
    session_id: str,
    confirmed: str = Form(""),
) -> HTMLResponse:
    deps = _deps(request)
    if confirmed not in {"on", "true", "1"}:
        with deps.request_connection() as conn:
            session_data = _session_row(deps, session_id, conn)
        templates = request.app.state.templates
        return templates.TemplateResponse(
            request,
            "formalize_session.html",
            {
                "title": f"paper-rag · Formalize · {session_id[:8]}",
                "session": session_data,
                "just_started": False,
                "error": "Confirmation is required to generate a statement.",
            },
        )
    try:
        with deps.request_connection() as conn:
            session = _get_session_or_raise(deps, session_id, conn)
            collection = str(session["collection"]) if session["collection"] is not None else None
            form_deps = deps.formalization_deps(conn=conn, collection=collection)
            generate_statement(session_id, deps=form_deps)
            session_data = _session_row(deps, session_id, conn)
    except PaperRagError as exc:
        with deps.request_connection() as conn:
            session_data = _session_row(deps, session_id, conn)
        templates = request.app.state.templates
        return templates.TemplateResponse(
            request,
            "formalize_session.html",
            {
                "title": f"paper-rag · Formalize · {session_id[:8]}",
                "session": session_data,
                "just_started": False,
                "error": str(exc),
            },
        )
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "formalize_session.html",
        {
            "title": f"paper-rag · Formalize · {session_id[:8]}",
            "session": session_data,
            "just_started": False,
        },
    )


@router.post(
    "/formalize/{session_id}/elaborate", response_class=HTMLResponse, include_in_schema=False
)
def formalize_elaborate(
    request: Request,
    session_id: str,
) -> HTMLResponse:
    """Run the F3 sandbox. No provider call; no cost preview needed (subprocess only).

    Fails closed (LeanProjectNotConfigured) when lean_project_dir is unset — the
    fail-closed path lives inside ``elaborate_statement`` and is reached by passing a
    placeholder compiler (never called when project_dir is None). This preserves the
    PR-4 behavior byte-identical: the session is marked FAILED with error_code
    ``LeanProjectNotConfigured``, not raised as an unhandled exception.
    """
    deps = _deps(request)
    try:
        with deps.request_connection() as conn:
            session = _get_session_or_raise(deps, session_id, conn)
            collection = str(session["collection"]) if session["collection"] is not None else None
            form_deps = deps.formalization_deps(conn=conn, collection=collection)
            # When lean_project_dir is unset, pass a placeholder compiler; elaborate_statement
            # returns the LeanProjectNotConfigured FAILED step before ever calling it.
            if form_deps.config.formalization.lean_project_dir is not None:
                compiler = deps.lean_compiler()
            else:
                compiler = _PlaceholderCompiler()
            elaborate_statement(session_id, deps=form_deps, compiler=compiler)
            session_data = _session_row(deps, session_id, conn)
    except PaperRagError as exc:
        with deps.request_connection() as conn:
            session_data = _session_row(deps, session_id, conn)
        templates = request.app.state.templates
        return templates.TemplateResponse(
            request,
            "formalize_session.html",
            {
                "title": f"paper-rag · Formalize · {session_id[:8]}",
                "session": session_data,
                "just_started": False,
                "error": str(exc),
            },
        )
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "formalize_session.html",
        {
            "title": f"paper-rag · Formalize · {session_id[:8]}",
            "session": session_data,
            "just_started": False,
        },
    )


@router.post(
    "/formalize/{session_id}/search/preview",
    response_class=HTMLResponse,
    include_in_schema=False,
)
def formalize_search_preview(
    request: Request,
    session_id: str,
) -> HTMLResponse:
    deps = _deps(request)
    with deps.request_connection() as conn:
        session = _session_row(deps, session_id, conn)
    statement_text = str(session["statement_text"])
    preview_request = GenerationRequest(
        task="formalization",
        system="Search for a Lean 4 proof by iterative tactic generation.",
        messages=[
            Message(
                role="user",
                content=f"Statement:\n{statement_text}\n\nSearch proof for Lean statement.",
            )
        ],
        metadata={"formalization_step": "proof_search"},
    )
    preview = preview_generation(
        "formalization",
        preview_request,
        config=deps.config,
        engine=deps.engine,
    )
    preview = preview.model_copy(
        update={"will_run": describe_will_run("proof search (closed-loop tactic loop)")}
    )
    templates = request.app.state.templates
    estimate_note = (
        "Estimate is an upper bound per search iteration. Proof search runs closed-loop tactic "
        "iterations against the F3 Lean 4 sandbox."
    )
    return templates.TemplateResponse(
        request,
        "formalize_preview.html",
        {
            "title": "paper-rag · Formalize · Preview Search",
            "action": "search",
            "form": {"statement": statement_text},
            "preview": preview.model_dump(),
            "session_id": session_id,
            "estimate_note": estimate_note,
        },
    )


@router.post(
    "/formalize/{session_id}/search",
    response_class=HTMLResponse,
    include_in_schema=False,
)
def formalize_search(
    request: Request,
    session_id: str,
    confirmed: str = Form(""),
) -> HTMLResponse:
    deps = _deps(request)
    # S07/ADR-043: one connection spans the entire handler -- session lookup,
    # formalization_deps, the provider call inside ProofSearchEngine.search(),
    # persist_proof_search_result(), and the final re-read used to render the
    # response are all one logical unit of work on one request-scoped connection.
    with deps.request_connection() as conn:
        if confirmed not in {"on", "true", "1"}:
            return _render_session_view(
                request,
                deps,
                session_id,
                conn,
                error="Confirmation is required to run proof search.",
            )

        session_data = _session_row(deps, session_id, conn)
        status = str(session_data["status"])
        if status not in {"STATEMENT_GENERATED", "STATEMENT_ELABORATED"}:
            return _render_session_view(
                request,
                deps,
                session_id,
                conn,
                error=(
                    f"Proof search requires STATEMENT_GENERATED or STATEMENT_ELABORATED; "
                    f"session is {status}."
                ),
            )

        gen = session_data.get("generated_statement")
        if not isinstance(gen, dict) or not gen.get("lean_source"):
            return _render_session_view(
                request, deps, session_id, conn, error="No Lean statement generated to search."
            )
        lean_source = str(gen["lean_source"])

        session = _get_session_or_raise(deps, session_id, conn)

        collection = str(session["collection"]) if session["collection"] is not None else None
        form_deps = deps.formalization_deps(conn=conn, collection=collection)

        project_dir = form_deps.config.formalization.lean_project_dir
        if project_dir is None:
            return _render_session_view(
                request,
                deps,
                session_id,
                conn,
                error=(
                    "LeanProjectNotConfigured: lean_project_dir must point to a pinned Lake project"
                ),
            )

        from paper_rag.formalization.oci import resolve_configured_toolchain_id

        try:
            toolchain_id = (
                str(session["toolchain_id"])
                if session["toolchain_id"]
                else resolve_configured_toolchain_id(form_deps.config.formalization, project_dir)
            )
        except PaperRagError as exc:
            return _render_session_view(request, deps, session_id, conn, error=str(exc))

        compiler = deps.lean_compiler()
        decision = form_deps.engine.decide(
            "formalization",
            form_deps.scope.collection_name,
            collection_scope=form_deps.scope,
        )
        model_id = decision.chain[0]
        provider = form_deps.provider_factory()

        from paper_rag.formalization.search import ProofSearchEngine

        form_cfg = form_deps.config.formalization
        engine = ProofSearchEngine(
            compiler=compiler,
            provider=provider,
            model_id=model_id,
            toolchain_id=toolchain_id,
            max_depth=4,
            timeout_s=form_cfg.elab_timeout_s,
            memory_cap_gb=form_cfg.memory_cap_gb,
            form_deps=form_deps,
        )

        result = engine.search(
            session_id=session_id,
            initial_code=lean_source,
            statement_text=str(session["statement_text"]),
        )

        goals_closed, _job_id, persist_error = persist_proof_search_result(
            session_id,
            deps=form_deps,
            toolchain_id=toolchain_id,
            result=result,
        )

        # Honest PR-5 label: compiler-validated candidate (full verification is a later PR).
        search_status = "GOALS_CLOSED" if goals_closed else "SEARCH_INCOMPLETE"
        error_msg = None
        if not goals_closed:
            error_msg = persist_error or result.error_message or "Could not close proof"

        updated_data = _session_row(deps, session_id, conn)
        templates = request.app.state.templates
        return templates.TemplateResponse(
            request,
            "formalize_session.html",
            {
                "title": f"paper-rag · Formalize · {session_id[:8]}",
                "session": updated_data,
                "just_started": False,
                "search_result": result,
                "search_status": search_status,
                "goals_closed": goals_closed,
                "error": error_msg,
            },
        )


def _render_session_view(
    request: Request,
    deps: GuiDeps,
    session_id: str,
    conn: sqlite3.Connection,
    error: str | None = None,
) -> HTMLResponse:
    session_data = _session_row(deps, session_id, conn)
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "formalize_session.html",
        {
            "title": f"paper-rag · Formalize · {session_id[:8]}",
            "session": session_data,
            "just_started": False,
            "error": error,
        },
    )


class _PlaceholderCompiler:
    """Never called; elaborate_statement returns FAILED before reaching compile()."""

    def compile(self, request):  # type: ignore[no-untyped-def]
        raise AssertionError("placeholder compiler should never be invoked")


def _render_start_error(
    request: Request,
    deps: GuiDeps,
    form: FormalizeStartForm,
    error: str,
) -> HTMLResponse:
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request,
        "formalize_start.html",
        {
            "title": "paper-rag · Formalize · Start",
            "collections": _picker_collections(deps, allow_private=form.allow_private),
            "allow_private": form.allow_private,
            "error": error,
            "statement": form.statement,
            "selected_collection": form.collection,
        },
    )
