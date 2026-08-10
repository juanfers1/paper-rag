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
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from paper_rag.collection_scope import CollectionScope
from paper_rag.config import AppConfig, idempotency_key, stable_hash
from paper_rag.db import CompilerRunsRepo, FormalizationSessionsRepo, JobsRepo
from paper_rag.domain.errors import BudgetExceededError
from paper_rag.domain.verification import (
    StatementElaborationEvidence,
    VerificationError,
    VerificationEvidence,
    VerificationStatus,
    assert_statement_elaborated,
    assert_transition,
    assert_verification_evidence,
)

if TYPE_CHECKING:
    from paper_rag.formalization.search import ProofSearchResult, ProofSearchStep
from paper_rag.errors import ConfigError, FormalizationError, LeanToolchainError
from paper_rag.formalization.interpretation import (
    INTERPRETATION_PROMPT_VERSION,
    NormalizedInterpretation,
    parse_interpretation,
    render_interpretation_prompt,
)
from paper_rag.formalization.lean import CompileRequest, LeanCompiler
from paper_rag.formalization.sandbox import resolve_toolchain_id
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

ELABORATION_JOB_VERSION = "lean_elaboration_v1"
PROOF_SEARCH_JOB_VERSION = "proof_search_v1"

# PR-5: proof search may run from these statuses only.
_SEARCH_ALLOWED_STATUSES = frozenset(
    {
        VerificationStatus.STATEMENT_GENERATED,
        VerificationStatus.STATEMENT_ELABORATED,
    }
)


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
    scope: CollectionScope
    project_id: str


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
    toolchain_id: str | None = None,
) -> FormalizationStep:
    deps.sessions.set_failed(
        session_id,
        error_code=error_code,
        error_message=error_message,
        toolchain_id=toolchain_id,
    )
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
    decision = deps.engine.decide(
        FORMALIZATION_TASK,
        deps.scope.collection_name,
        collection_scope=deps.scope,
    )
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
            deps.scope.collection_name,
            collection_scope=deps.scope,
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
        collection=deps.scope.collection_name,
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


def _create_elaboration_job(
    session_id: str,
    *,
    deps: FormalizationDeps,
    submitted_source_hash: str,
    toolchain_id: str,
) -> str:
    input_hash = stable_hash(
        {
            "formalization_session_id": session_id,
            "submitted_source_hash": submitted_source_hash,
        }
    )
    limits = {
        "toolchain_id": toolchain_id,
        "timeout_s": deps.config.formalization.elab_timeout_s,
        "memory_cap_gb": deps.config.formalization.memory_cap_gb,
        "network_disabled": deps.config.formalization.network_disabled,
    }
    job_key = idempotency_key(
        task_name=FORMALIZATION_TASK,
        input_content_hash=input_hash,
        prompt_version=ELABORATION_JOB_VERSION,
        requested_model_id="",
        generation_parameters={"provider_call_skipped": True, **limits},
        relevant_config_hash=deps.config.config_hash,
    )
    metadata: dict[str, object] = {
        "formalization_session_id": session_id,
        "formalization_step": "elaboration",
        "provider_call_skipped": True,
        "submitted_source_hash": submitted_source_hash,
        **limits,
    }
    job_id, created = deps.jobs.get_or_create(
        project_id=deps.project_id,
        task_name=FORMALIZATION_TASK,
        idempotency_key=job_key,
        requested_model_id=None,
        prompt_version=ELABORATION_JOB_VERSION,
        config_hash=deps.config.config_hash,
        input_content_hash=input_hash,
        metadata=metadata,
    )
    if not created:
        deps.jobs.restart(job_id)
    deps.jobs.merge_metadata(job_id, metadata)
    return job_id


def _bind_success_evidence(
    result: ProofSearchResult,
    expected_toolchain_id: str | None = None,
) -> tuple[VerificationEvidence, int] | str:
    """Bind verification evidence to ``result.final_code`` and its compiler step.

    Returns ``(evidence, success_step_index)`` or an error message string.
    """
    evidence = result.verification_evidence
    if evidence is None:
        return "proof search reported success without verification evidence"
    if expected_toolchain_id is not None and evidence.toolchain_id != expected_toolchain_id:
        return "verification evidence toolchain_id does not match persistence toolchain_id"

    final_hash = stable_hash(result.final_code)
    if evidence.submitted_source_hash != final_hash:
        return (
            "verification evidence submitted_source_hash does not match "
            f"stable_hash(final_code) ({evidence.submitted_source_hash} != {final_hash})"
        )
    if evidence.compiled_source_hash != final_hash:
        return (
            "verification evidence compiled_source_hash does not match "
            f"stable_hash(final_code) ({evidence.compiled_source_hash} != {final_hash})"
        )

    if result.frozen_prefix is not None and not result.final_code.startswith(result.frozen_prefix):
        return "final_code does not preserve the frozen declaration prefix"

    success_idx: int | None = None
    for idx in range(len(result.steps) - 1, -1, -1):
        step = result.steps[idx]
        if step.full_code != result.final_code:
            continue
        if stable_hash(step.full_code) != final_hash:
            continue
        if step.exit_code != evidence.compiler_exit_code:
            continue
        if step.unsolved_goals != evidence.unsolved_goals:
            continue
        if step.target_declaration_exists != evidence.target_declaration_exists:
            continue
        if step.compiled_source_hash != evidence.compiled_source_hash:
            continue
        if step.compiler_attempt_id != evidence.compiler_attempt_id:
            continue
        if step.audit_attempt_id != evidence.audit_attempt_id:
            continue
        if step.compiled_artifact_hash != evidence.compiled_artifact_hash:
            continue
        if step.proof_audit != evidence.proof_audit:
            continue
        success_idx = idx
        break

    if success_idx is None:
        return "no compiler step matches final_code and verification evidence"

    try:
        assert_verification_evidence(evidence)
    except VerificationError as exc:
        return str(exc)

    return evidence, success_idx


def persist_proof_search_result(
    session_id: str,
    *,
    deps: FormalizationDeps,
    toolchain_id: str,
    result: ProofSearchResult,
) -> tuple[bool, str | None, str | None]:
    """Persist proof-search compiler runs and, on success, freeze the lean source.

    Returns ``(persisted_success, job_id, error_message)``.

    PR-5 boundary: never advances past statement statuses. On success, updates
    ``generated_statement_json`` only (status preserved) after evidence is bound to
    ``final_code`` and the matching compiler step. Run rows, source update, and job
    metadata commit in one SQLite transaction.
    """
    _validate_deps(deps)
    session = _get_session(session_id, deps)
    status = _status_of(session)
    if status not in _SEARCH_ALLOWED_STATUSES:
        return (
            False,
            None,
            f"session {session_id} is {status.value}; proof search requires "
            f"STATEMENT_GENERATED or STATEMENT_ELABORATED",
        )

    input_hash = stable_hash(
        {
            "formalization_session_id": session_id,
            "toolchain_id": toolchain_id,
            "final_code_hash": stable_hash(result.final_code),
            # A retry with the same final source but different compiler evidence is a distinct
            # proof-search attempt.  This also prevents a run under another manifest-hashed
            # Lean toolchain from sharing an idempotency key.
            "steps": [
                {
                    "full_code_hash": stable_hash(step.full_code),
                    "exit_code": step.exit_code,
                    "timed_out": step.timed_out,
                    "target_declaration_exists": step.target_declaration_exists,
                    "unsolved_goals": step.unsolved_goals,
                    "transitive_axioms": step.transitive_axioms,
                    "compiled_source_hash": step.compiled_source_hash,
                    "compiler_attempt_id": step.compiler_attempt_id,
                    "audit_attempt_id": step.audit_attempt_id,
                    "compiled_artifact_hash": step.compiled_artifact_hash,
                    "proof_audit": step.proof_audit.model_dump(mode="json"),
                }
                for step in result.steps
            ],
        }
    )
    job_key = idempotency_key(
        task_name=FORMALIZATION_TASK,
        input_content_hash=input_hash,
        prompt_version=PROOF_SEARCH_JOB_VERSION,
        requested_model_id="",
        generation_parameters={"provider_call_skipped": True, "proof_search": True},
        relevant_config_hash=deps.config.config_hash,
    )
    base_metadata: dict[str, object] = {
        "formalization_session_id": session_id,
        "formalization_step": "proof_search",
        "provider_call_skipped": True,
        "toolchain_id": toolchain_id,
        "search_success": result.success,
        "total_duration_ms": result.total_duration_ms,
    }
    job_id, created = deps.jobs.get_or_create(
        project_id=deps.project_id,
        task_name=FORMALIZATION_TASK,
        idempotency_key=job_key,
        requested_model_id=None,
        prompt_version=PROOF_SEARCH_JOB_VERSION,
        config_hash=deps.config.config_hash,
        input_content_hash=input_hash,
        metadata=base_metadata,
    )
    if not created:
        deps.jobs.restart(job_id)

    # Shared connection for a single commit covering runs + source + job metadata.
    conn = deps.jobs._conn

    if result.cost_cap_exceeded:
        message = result.cost_cap_message or result.error_message or "session cost cap exceeded"
        with conn:
            _insert_search_runs(conn, session_id, job_id, toolchain_id, result)
            _replace_job_metadata_tx(conn, job_id, {**base_metadata, "search_error": message})
            _finish_job_tx(
                conn,
                job_id,
                status="failed",
                error_code="SessionCostCapExceeded",
                error_message=message,
            )
            conn.execute(
                "UPDATE formalization_sessions SET status='FAILED', error_code=?, "
                "error_message=?, toolchain_id=COALESCE(?, toolchain_id), "
                "updated_at=datetime('now') WHERE id=?",
                ("SessionCostCapExceeded", message, toolchain_id, session_id),
            )
        return False, job_id, message

    if not result.success:
        message = result.error_message or "proof search did not close goals"
        with conn:
            last_run_id = _insert_search_runs(conn, session_id, job_id, toolchain_id, result)
            _replace_job_metadata_tx(
                conn,
                job_id,
                {
                    **base_metadata,
                    "compiler_run_id": last_run_id,
                    "search_error": message,
                },
            )
            _finish_job_tx(conn, job_id, status="succeeded")
        return False, job_id, message

    bound = _bind_success_evidence(result, expected_toolchain_id=toolchain_id)
    if isinstance(bound, str):
        message = bound
        with conn:
            _insert_search_runs(conn, session_id, job_id, toolchain_id, result)
            _replace_job_metadata_tx(
                conn,
                job_id,
                {**base_metadata, "search_error": message, "goals_closed": False},
            )
            _finish_job_tx(
                conn,
                job_id,
                status="failed",
                error_code="VerificationEvidenceBindingFailed",
                error_message=message,
            )
        return False, job_id, message

    evidence, success_idx = bound
    statement = GeneratedStatement.model_validate_json(session["generated_statement_json"])
    # Preserve the original declaration_name from the session row (frozen header).
    updated = GeneratedStatement(
        lean_source=result.final_code,
        declaration_name=statement.declaration_name,
    )
    updated_json = updated.model_dump_json()

    with conn:
        last_run_id = _insert_search_runs(conn, session_id, job_id, toolchain_id, result)
        # Prefer the run id of the bound success step when available.
        success_run_id = last_run_id
        if success_idx is not None:
            # Runs are inserted in step order; lastrowids are sequential per insert.
            # Re-read the run for this step's source hash to get the exact id.
            submitted = stable_hash(result.steps[success_idx].full_code)
            success_step = result.steps[success_idx]
            row = conn.execute(
                "SELECT id FROM compiler_runs WHERE session_id=? AND job_id=? "
                "AND submitted_source_hash=? AND compiler_attempt_id=? "
                "AND audit_attempt_id=? ORDER BY id DESC LIMIT 1",
                (
                    session_id,
                    job_id,
                    submitted,
                    success_step.compiler_attempt_id,
                    success_step.audit_attempt_id,
                ),
            ).fetchone()
            if row is None:
                raise RuntimeError("persisted compiler run cannot be rebound to success audit")
            success_run_id = int(row["id"])

        cursor = conn.execute(
            "UPDATE formalization_sessions SET generated_statement_json=?, "
            "updated_at=datetime('now') WHERE id=?",
            (updated_json, session_id),
        )
        if cursor.rowcount == 0:
            raise KeyError(f"formalization session not found: {session_id}")

        _replace_job_metadata_tx(
            conn,
            job_id,
            {
                **base_metadata,
                "compiler_run_id": success_run_id,
                "verification_evidence": evidence.model_dump(),
                "goals_closed": True,
                "final_code_hash": stable_hash(result.final_code),
                "success_step_index": success_idx,
            },
        )
        _finish_job_tx(conn, job_id, status="succeeded")

    return True, job_id, None


def _insert_search_runs(
    conn: sqlite3.Connection,
    session_id: str,
    job_id: str,
    toolchain_id: str,
    result: ProofSearchResult,
) -> int | None:
    """Insert compiler runs with verbatim compiler fields. Returns last run id."""
    last_run_id: int | None = None
    for step in result.steps:
        submitted = stable_hash(step.full_code)
        # Preserve missing compiled hash as NULL — never synthesize from submitted.
        compiled = step.compiled_source_hash
        cur = conn.execute(
            "INSERT INTO compiler_runs (session_id, job_id, toolchain_id, "
            "submitted_source_hash, compiled_source_hash, exit_code, timed_out, "
            "target_declaration_exists, unsolved_goals, transitive_axioms_json, "
            "stdout, stderr, duration_ms, compiler_attempt_id, compiled_artifact_hash, "
            "audit_status, audit_format_version, audit_envelope_json, audit_attempt_id, "
            "audit_target_declaration, "
            "audit_submitted_source_hash, audit_compiled_source_hash, "
            "audit_compiled_artifact_hash, audit_toolchain_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session_id,
                job_id,
                toolchain_id,
                submitted,
                compiled,
                step.exit_code,
                int(step.timed_out),
                int(step.target_declaration_exists),
                step.unsolved_goals,
                json.dumps(list(step.transitive_axioms), sort_keys=True),
                step.stdout,
                step.stderr,
                step.duration_ms,
                step.compiler_attempt_id,
                step.compiled_artifact_hash,
                step.proof_audit.status.value,
                _single_audit_field(step, "schema_version"),
                json.dumps(step.proof_audit.model_dump(mode="json"), sort_keys=True),
                step.audit_attempt_id,
                _single_audit_field(step, "target_declaration"),
                _single_audit_field(step, "submitted_source_hash"),
                _single_audit_field(step, "compiled_source_hash"),
                _single_audit_field(step, "compiled_artifact_hash"),
                _single_audit_field(step, "toolchain_id"),
            ),
        )
        if cur.lastrowid is not None:
            last_run_id = int(cur.lastrowid)
    return last_run_id


def _single_audit_field(step: ProofSearchStep, field_name: str) -> str | None:
    """Return a field only from one schema-valid envelope; never synthesize evidence."""
    from paper_rag.domain.proof_audit import ProofAuditEnvelope

    audit = step.proof_audit
    if len(audit.envelopes) != 1:
        return None
    try:
        envelope = ProofAuditEnvelope.model_validate(audit.envelopes[0])
    except ValueError:
        return None
    value = getattr(envelope, field_name)
    return str(value)


def _replace_job_metadata_tx(
    conn: sqlite3.Connection, job_id: str, values: dict[str, object]
) -> None:
    """Replace attempt metadata rather than leaking a prior retry's success fields."""
    if conn.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is None:
        raise KeyError(f"job not found: {job_id}")
    conn.execute(
        "UPDATE jobs SET metadata_json=? WHERE id=?",
        (json.dumps(values, sort_keys=True), job_id),
    )


def _finish_job_tx(
    conn: sqlite3.Connection,
    job_id: str,
    *,
    status: str,
    error_code: str | None = None,
    error_message: str | None = None,
) -> None:
    conn.execute(
        "UPDATE jobs SET status=?, finished_at=datetime('now'), "
        "error_code=?, error_message=? WHERE id=?",
        (status, error_code, error_message, job_id),
    )


def elaborate_statement(
    session_id: str,
    *,
    deps: FormalizationDeps,
    compiler: LeanCompiler,
) -> FormalizationStep:
    """Compile the generated statement and gate STATEMENT_ELABORATED on persisted evidence."""

    _validate_deps(deps)
    session = _get_session(session_id, deps)
    status = _status_of(session)
    if status is not VerificationStatus.STATEMENT_GENERATED:
        raise FormalizationError(
            f"session {session_id} is {status.value}; elaborating a statement requires "
            f"{VerificationStatus.STATEMENT_GENERATED.value}"
        )
    statement = GeneratedStatement.model_validate_json(session["generated_statement_json"])
    project_dir = deps.config.formalization.lean_project_dir
    if project_dir is None:
        return _mark_failed(
            session_id,
            deps=deps,
            job_id=None,
            error_code="LeanProjectNotConfigured",
            error_message="formalization.lean_project_dir must point to a pinned Lake project",
        )

    try:
        toolchain_id = resolve_toolchain_id(project_dir)
    except LeanToolchainError as exc:
        return _mark_failed(
            session_id,
            deps=deps,
            job_id=None,
            error_code=type(exc).__name__,
            error_message=str(exc),
        )

    submitted_source_hash = stable_hash(statement.lean_source)
    job_id = _create_elaboration_job(
        session_id,
        deps=deps,
        submitted_source_hash=submitted_source_hash,
        toolchain_id=toolchain_id,
    )
    request = CompileRequest(
        session_id=session_id,
        lean_source=statement.lean_source,
        toolchain_id=toolchain_id,
        timeout_s=deps.config.formalization.elab_timeout_s,
        memory_cap_gb=deps.config.formalization.memory_cap_gb,
    )
    try:
        result = compiler.compile(request)
    except FormalizationError as exc:
        deps.jobs.finish(
            job_id,
            status="failed",
            error_code=type(exc).__name__,
            error_message=str(exc),
        )
        return _mark_failed(
            session_id,
            deps=deps,
            job_id=job_id,
            error_code=type(exc).__name__,
            error_message=str(exc),
            toolchain_id=toolchain_id,
        )
    except OSError as exc:
        message = f"Lean compiler process could not be started: {exc}"
        deps.jobs.finish(
            job_id,
            status="failed",
            error_code="CompilerExecutionError",
            error_message=message,
        )
        return _mark_failed(
            session_id,
            deps=deps,
            job_id=job_id,
            error_code="CompilerExecutionError",
            error_message=message,
            toolchain_id=toolchain_id,
        )

    run_id = deps.compiler_runs.insert(
        session_id=session_id,
        job_id=job_id,
        toolchain_id=toolchain_id,
        submitted_source_hash=submitted_source_hash,
        compiled_source_hash=result.compiled_source_hash,
        exit_code=result.exit_code,
        timed_out=result.timed_out,
        target_declaration_exists=result.target_declaration_exists,
        unsolved_goals=result.unsolved_goals,
        transitive_axioms=result.transitive_axioms,
        stdout=result.stdout,
        stderr=result.stderr,
        duration_ms=result.duration_ms,
        compiler_attempt_id=result.compiler_attempt_id,
        audit_attempt_id=result.audit_attempt_id,
        compiled_artifact_hash=result.compiled_artifact_hash,
        proof_audit=result.proof_audit,
    )
    deps.jobs.merge_metadata(job_id, {"compiler_run_id": run_id})
    evidence = StatementElaborationEvidence(
        compiler_exit_code=result.exit_code,
        target_declaration_exists=result.target_declaration_exists,
        timed_out=result.timed_out,
        compiled_source_hash=result.compiled_source_hash,
        submitted_source_hash=submitted_source_hash,
    )
    try:
        assert_statement_elaborated(evidence)
        assert_transition(status, VerificationStatus.STATEMENT_ELABORATED)
    except VerificationError as exc:
        deps.jobs.finish(
            job_id,
            status="failed",
            error_code="StatementElaborationFailed",
            error_message=str(exc),
        )
        return _mark_failed(
            session_id,
            deps=deps,
            job_id=job_id,
            error_code="StatementElaborationFailed",
            error_message=str(exc),
            toolchain_id=toolchain_id,
        )

    deps.sessions.set_elaborated(session_id, toolchain_id=toolchain_id)
    deps.jobs.finish(job_id, status="succeeded")
    return FormalizationStep(
        session_id=session_id,
        status=VerificationStatus.STATEMENT_ELABORATED,
        interpretation=NormalizedInterpretation.model_validate_json(session["interpretation_json"]),
        generated_statement=statement,
        job_id=job_id,
    )
