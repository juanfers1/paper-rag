"""Statement-formalization session engine (ADR-031, ADR-034, ADR-035).

F1 implements the first two transitions: DRAFT -> INTERPRETATION_PROPOSED (a model call,
proposing a NormalizedInterpretation) and INTERPRETATION_PROPOSED -> INTERPRETATION_CONFIRMED
(an explicit human action, never automatic). Statement generation (F2) and elaboration (F3/F4)
extend this module without touching these two transitions.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

from paper_rag.config import AppConfig, stable_hash
from paper_rag.db import CompilerRunsRepo, FormalizationSessionsRepo, JobsRepo
from paper_rag.domain.errors import BudgetExceededError
from paper_rag.domain.verification import VerificationStatus
from paper_rag.errors import ConfigError, FormalizationError
from paper_rag.formalization.interpretation import (
    INTERPRETATION_PROMPT_VERSION,
    NormalizedInterpretation,
    parse_interpretation,
    render_interpretation_prompt,
)
from paper_rag.formalization.statements import (
    STATEMENT_PROMPT_VERSION,
    GeneratedStatement,
    parse_statement_response,
    render_statement_prompt,
)
from paper_rag.policy import PolicyEngine, generate_with_policy
from paper_rag.providers import GenerationRequest, Message, ProviderRegistry

FORMALIZATION_TASK = "formalization"
GENERATION_MAX_TOKENS = 2048


class FormalizationStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    status: VerificationStatus
    interpretation: NormalizedInterpretation | None = None
    generated_statement: GeneratedStatement | None = None
    job_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class FormalizationDeps:
    config: AppConfig
    engine: PolicyEngine
    provider_factory: Callable[[], ProviderRegistry]
    jobs: JobsRepo
    sessions: FormalizationSessionsRepo
    compiler_runs: CompilerRunsRepo
    project_id: str
    collection: str | None = None


class _CostCapExceeded(Exception):
    def __init__(self, job_id: str, message: str):
        super().__init__(message)
        self.job_id = job_id
        self.message = message


def _validate_deps(deps: FormalizationDeps) -> None:
    if deps.config.config_hash != deps.engine.config.config_hash:
        raise ConfigError("FormalizationDeps config must match PolicyEngine config")


def _get_session(session_id: str, deps: FormalizationDeps) -> sqlite3.Row:
    session = deps.sessions.get(session_id)
    if session is None:
        raise FormalizationError(f"formalization session not found: {session_id}")
    return session


def _status_of(session: sqlite3.Row) -> VerificationStatus:
    return VerificationStatus(session["status"])


def _session_job_ids(session_id: str, jobs: JobsRepo) -> list[str]:
    result: list[str] = []
    for job in jobs.list_for_task(FORMALIZATION_TASK):
        parsed = json.loads(job["metadata_json"] or "{}")
        if parsed.get("formalization_session_id") == session_id:
            result.append(str(job["id"]))
    return list(dict.fromkeys(result))


def _mark_failed(
    session_id: str,
    *,
    deps: FormalizationDeps,
    job_id: str | None,
    error_code: str,
    error_message: str,
) -> FormalizationStep:
    deps.sessions.set_failed(session_id, error_code=error_code, error_message=error_message)
    return FormalizationStep(
        session_id=session_id,
        status=VerificationStatus.FAILED,
        job_id=job_id,
        error_code=error_code,
        error_message=error_message,
    )


def _within_session_cap(
    session_id: str,
    model_id: str,
    request: GenerationRequest,
    *,
    deps: FormalizationDeps,
) -> tuple[bool, float, float | None, bool]:
    session_job_ids = _session_job_ids(session_id, deps.jobs)
    spent, unknown_cost = deps.jobs.provider_cost_for_jobs(session_job_ids)
    estimate = deps.engine.estimate_request_cost(model_id, request)
    cap = deps.config.formalization.max_cost_per_session_usd
    exceeded = spent >= cap or (estimate is not None and spent + estimate > cap)
    return exceeded, spent, estimate, unknown_cost


def _prepare_generation(
    session_id: str,
    *,
    deps: FormalizationDeps,
    system: str,
    user: str,
    prompt_version: str,
    extra_metadata: dict[str, object],
) -> tuple[str, str]:
    """Ensure the job, enforce the session cost cap (ADR-035), then generate.

    Returns (job_id, generated_text). Raises _CostCapExceeded (caught by callers, which
    mark the session FAILED per ADR-035 — there is no PAUSED verification status) if the
    session's cumulative cost cap would be exceeded before this call.
    """

    request = GenerationRequest(
        task=FORMALIZATION_TASK,
        system=system,
        messages=[Message(role="user", content=user)],
        max_tokens=GENERATION_MAX_TOKENS,
        metadata={
            "formalization_session_id": session_id,
            "prompt_template_version": prompt_version,
            **extra_metadata,
        },
    )
    decision = deps.engine.decide(FORMALIZATION_TASK, deps.collection)
    model_id = decision.chain[0]
    providers = deps.provider_factory()
    job_id, _ = providers.ensure_job(model_id, request)

    exceeded, spent, estimate, unknown_cost = _within_session_cap(
        session_id, model_id, request, deps=deps
    )
    cap = deps.config.formalization.max_cost_per_session_usd
    if exceeded:
        message = f"session cost cap ${cap:.6f} would be exceeded"
        deps.jobs.merge_metadata(
            job_id,
            {
                "formalization_session_id": session_id,
                "session_cost_cap_usd": cap,
                "session_known_cost_usd": spent,
                "next_request_estimate_usd": estimate,
                "session_has_unknown_cost": unknown_cost,
                **extra_metadata,
            },
        )
        deps.jobs.finish(
            job_id,
            status="failed",
            error_code="SessionCostCapExceeded",
            error_message=message,
        )
        raise _CostCapExceeded(job_id, message)

    deps.jobs.merge_metadata(
        job_id,
        {"formalization_session_id": session_id, **extra_metadata},
    )
    try:
        generated = generate_with_policy(
            deps.engine,
            providers,
            FORMALIZATION_TASK,
            request,
            deps.collection,
        )
    except BudgetExceededError as exc:
        message = str(exc)
        deps.jobs.finish(
            job_id,
            status="failed",
            error_code="BudgetExceededError",
            error_message=message,
        )
        raise _CostCapExceeded(job_id, message) from exc
    return job_id, generated.text


def _propose_interpretation(
    session_id: str,
    statement_text: str,
    *,
    deps: FormalizationDeps,
) -> FormalizationStep:
    system, user = render_interpretation_prompt(statement_text)
    statement_hash = stable_hash(statement_text)
    try:
        job_id, text = _prepare_generation(
            session_id,
            deps=deps,
            system=system,
            user=user,
            prompt_version=INTERPRETATION_PROMPT_VERSION,
            extra_metadata={
                "formalization_step": "interpretation",
                "statement_text_hash": statement_hash,
            },
        )
    except _CostCapExceeded as exc:
        return _mark_failed(
            session_id,
            deps=deps,
            job_id=exc.job_id,
            error_code="SessionCostCapExceeded",
            error_message=exc.message,
        )

    try:
        interpretation = parse_interpretation(text)
    except FormalizationError as exc:
        return _mark_failed(
            session_id,
            deps=deps,
            job_id=job_id,
            error_code="MalformedInterpretation",
            error_message=str(exc),
        )

    deps.sessions.set_interpretation(
        session_id,
        status=VerificationStatus.INTERPRETATION_PROPOSED.value,
        interpretation_json=interpretation.model_dump_json(),
    )
    return FormalizationStep(
        session_id=session_id,
        status=VerificationStatus.INTERPRETATION_PROPOSED,
        interpretation=interpretation,
        job_id=job_id,
    )


def start_formalization(statement_text: str, *, deps: FormalizationDeps) -> FormalizationStep:
    """Create a session and propose its interpretation (DRAFT -> INTERPRETATION_PROPOSED)."""

    _validate_deps(deps)
    statement_text = statement_text.strip()
    if not statement_text:
        raise FormalizationError("a formalization session requires a non-empty statement")
    session_id = deps.sessions.create(
        project_id=deps.project_id,
        statement_text=statement_text,
        collection=deps.collection,
    )
    return _propose_interpretation(session_id, statement_text, deps=deps)


def confirm_interpretation(
    session_id: str,
    *,
    deps: FormalizationDeps,
    edited: NormalizedInterpretation | None = None,
) -> FormalizationStep:
    """Explicit human confirmation (ADR-034): never automatic, optional edit accepted."""

    _validate_deps(deps)
    session = _get_session(session_id, deps)
    status = _status_of(session)
    if status is not VerificationStatus.INTERPRETATION_PROPOSED:
        raise FormalizationError(
            f"session {session_id} is {status.value}; confirming an interpretation requires "
            f"{VerificationStatus.INTERPRETATION_PROPOSED.value}"
        )
    current = NormalizedInterpretation.model_validate_json(session["interpretation_json"])
    final = edited if edited is not None else current
    deps.sessions.set_interpretation(
        session_id,
        status=VerificationStatus.INTERPRETATION_CONFIRMED.value,
        interpretation_json=final.model_dump_json(),
    )
    return FormalizationStep(
        session_id=session_id,
        status=VerificationStatus.INTERPRETATION_CONFIRMED,
        interpretation=final,
    )


def generate_statement(session_id: str, *, deps: FormalizationDeps) -> FormalizationStep:
    """INTERPRETATION_CONFIRMED -> STATEMENT_GENERATED: a candidate Lean statement, never
    an attempted proof (statements.parse_statement_response enforces the `sorry` body)."""

    _validate_deps(deps)
    session = _get_session(session_id, deps)
    status = _status_of(session)
    if status is not VerificationStatus.INTERPRETATION_CONFIRMED:
        raise FormalizationError(
            f"session {session_id} is {status.value}; generating a statement requires "
            f"{VerificationStatus.INTERPRETATION_CONFIRMED.value}"
        )
    interpretation = NormalizedInterpretation.model_validate_json(session["interpretation_json"])
    system, user = render_statement_prompt(interpretation)
    try:
        job_id, text = _prepare_generation(
            session_id,
            deps=deps,
            system=system,
            user=user,
            prompt_version=STATEMENT_PROMPT_VERSION,
            extra_metadata={"formalization_step": "statement_generation"},
        )
    except _CostCapExceeded as exc:
        return _mark_failed(
            session_id,
            deps=deps,
            job_id=exc.job_id,
            error_code="SessionCostCapExceeded",
            error_message=exc.message,
        )

    try:
        statement = parse_statement_response(text)
    except FormalizationError as exc:
        return _mark_failed(
            session_id,
            deps=deps,
            job_id=job_id,
            error_code="MalformedStatement",
            error_message=str(exc),
        )

    deps.sessions.set_generated_statement(
        session_id,
        status=VerificationStatus.STATEMENT_GENERATED.value,
        generated_statement_json=statement.model_dump_json(),
    )
    return FormalizationStep(
        session_id=session_id,
        status=VerificationStatus.STATEMENT_GENERATED,
        interpretation=interpretation,
        generated_statement=statement,
        job_id=job_id,
    )
