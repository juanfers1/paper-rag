"""Persisted Socratic tutoring sessions grounded by one frozen fusion result."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from paper_rag.collection_scope import CollectionScope, hydrate_source
from paper_rag.config import AppConfig, idempotency_key, stable_hash
from paper_rag.db import (
    JobsRepo,
    ProofUnitsRepo,
    SocraticSessionsRepo,
    SocraticTurnsRepo,
    TechniqueCardsRepo,
)
from paper_rag.domain.errors import BudgetExceededError
from paper_rag.errors import ConfigError, SocraticError
from paper_rag.policy import PolicyEngine, generate_with_policy
from paper_rag.providers import GenerationRequest, Message, ProviderRegistry
from paper_rag.retrieval import FusionDeps, GateDecision, fused_retrieve
from paper_rag.retrieval.context import ContextExcerpt, serialize_untrusted_context
from paper_rag.socratic.contracts import (
    HINT_PROMPT_VERSION,
    HintLevel,
    prompt_version_for,
)
from paper_rag.socratic.guard import GuardReport, check_contract
from paper_rag.socratic.prompts import apply_grounding_notice, render_hint_prompt

HINT_MAX_TOKENS = 512


class HintTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn_id: str | None = None
    level: HintLevel
    hint_text: str | None = None
    refusal: str | None = None
    job_id: str
    guard: GuardReport
    context_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _hint_or_refusal(self) -> HintTurn:
        if (self.hint_text is None) == (self.refusal is None):
            raise ValueError("a hint turn contains exactly one of hint_text or refusal")
        return self


class SessionStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    grounded: bool
    gate: GateDecision
    first_turn: HintTurn | None = None


@dataclass(frozen=True)
class SocraticDeps:
    config: AppConfig
    engine: PolicyEngine
    provider_factory: Callable[[], ProviderRegistry]
    fusion: FusionDeps
    jobs: JobsRepo
    sessions: SocraticSessionsRepo
    turns: SocraticTurnsRepo
    proof_units: ProofUnitsRepo
    cards: TechniqueCardsRepo
    scope: CollectionScope
    connection: sqlite3.Connection
    project_id: str
    prompt_version: str = HINT_PROMPT_VERSION


@dataclass(frozen=True)
class FrozenContext:
    grounded: bool
    gate: GateDecision
    context_ids: list[str]


def _validate_deps(deps: SocraticDeps) -> None:
    if deps.config.config_hash != deps.engine.config.config_hash:
        raise ConfigError("SocraticDeps config must match PolicyEngine config")
    if deps.prompt_version != HINT_PROMPT_VERSION:
        raise ConfigError(
            f"unsupported Socratic prompt version {deps.prompt_version!r}; "
            f"expected {HINT_PROMPT_VERSION!r}"
        )


def _as_level(value: int) -> HintLevel:
    if value not in (1, 2, 3, 4):
        raise SocraticError(f"hint level must be between 1 and 4, got {value}")
    return cast(HintLevel, value)


def resolve_frozen_context(
    statement: str,
    user_progress: str,
    *,
    fusion: FusionDeps,
    proof_units: ProofUnitsRepo,
    scope: CollectionScope,
) -> FrozenContext:
    query = f"{statement}\n\nUser progress:\n{user_progress}"
    result = fused_retrieve(query, deps=fusion, scope=scope)
    context_ids = [
        candidate.candidate_id
        for candidate in result.candidates
        if (
            (unit := proof_units.get(candidate.candidate_id)) is not None
            and unit["status"] == "validated"
            and str(unit["paper_id"]) == candidate.paper_id
            and scope.allows_paper(str(unit["paper_id"]))
        )
    ]
    gate = result.gate
    if not gate.abstain and not context_ids:
        gate = GateDecision(
            abstain=True,
            reason="no_validated_proof_candidates",
            top_score=gate.top_score,
            supporting_signals=gate.supporting_signals,
        )
    return FrozenContext(grounded=not gate.abstain, gate=gate, context_ids=context_ids)


def _state_metadata(
    session_id: str,
    level: HintLevel,
    state: FrozenContext,
    problem_hash: str,
) -> dict[str, object]:
    return {
        "socratic_session_id": session_id,
        "hint_level": level,
        "prompt_template_version": prompt_version_for(level),
        "statement_progress_hash": problem_hash,
        "grounded": state.grounded,
        "gate_decision": state.gate.model_dump(mode="json"),
        "retrieval_context_ids": state.context_ids,
    }


def _load_frozen_context(session_id: str, deps: SocraticDeps) -> FrozenContext:
    for job in reversed(deps.jobs.list_for_task("proof_guidance")):
        metadata = json.loads(job["metadata_json"] or "{}")
        if metadata.get("socratic_session_id") != session_id:
            continue
        raw_ids = metadata.get("retrieval_context_ids", [])
        raw_gate = metadata.get("gate_decision")
        if not isinstance(raw_ids, list) or not isinstance(raw_gate, dict):
            continue
        return FrozenContext(
            grounded=bool(metadata.get("grounded")),
            gate=GateDecision.model_validate(raw_gate),
            context_ids=[str(value) for value in raw_ids],
        )
    raise SocraticError(f"session {session_id} has no persisted frozen retrieval context")


def load_context_material(
    state: FrozenContext,
    *,
    proof_units: ProofUnitsRepo,
    cards: TechniqueCardsRepo,
    scope: CollectionScope,
    connection: sqlite3.Connection,
    max_bytes: int,
    max_tokens: int,
) -> tuple[list[sqlite3.Row], list[str], str]:
    if not state.grounded:
        return [], [], ""
    candidate_units: list[sqlite3.Row] = []
    for unit_id in state.context_ids:
        unit = proof_units.get_with_source(unit_id)
        if (
            unit is None
            or unit["status"] != "validated"
            or not scope.allows_paper(str(unit["paper_id"]))
        ):
            raise SocraticError(
                f"frozen ProofUnit {unit_id} is unavailable or no longer validated; "
                "start a new session"
            )
        candidate_units.append(unit)
    cards_by_unit: dict[str, list[sqlite3.Row]] = {}
    for card in cards.list_all():
        cards_by_unit.setdefault(str(card["proof_unit_id"]), []).append(card)
    details: dict[str, tuple[list[str], str]] = {}
    proposed: list[ContextExcerpt] = []
    for unit in candidate_units:
        unit_cards = cards_by_unit.get(str(unit["id"]), [])
        techniques: list[str] = []
        summaries: list[str] = []
        for card in unit_cards:
            values = json.loads(card["techniques_json"] or "[]")
            techniques.extend(str(value) for value in values if isinstance(value, str))
            summaries.append(str(card["summary"]))
        hydrated = hydrate_source(connection, scope, str(unit["paper_id"]))
        if hydrated is None:
            continue
        text = (
            f"Statement: {unit['statement_text']}\n"
            f"Proof: {unit['proof_text']}\n"
            f"Techniques: {', '.join(techniques) or '(none)'}\n"
            f"Technique-card summary: {'; '.join(summaries) or '(none)'}"
        )
        details[str(unit["id"])] = (techniques, text)
        proposed.append(
            ContextExcerpt(
                source_id=str(unit["id"]),
                paper_id=str(unit["paper_id"]),
                title=hydrated.title,
                authors=tuple(hydrated.authors),
                text=text,
            )
        )
    context, selected = serialize_untrusted_context(
        proposed, max_bytes=max_bytes, max_tokens=max_tokens
    )
    selected_ids = {excerpt.source_id for excerpt in selected}
    units = [unit for unit in candidate_units if str(unit["id"]) in selected_ids]
    vocab = [value for unit_id in selected_ids for value in details[unit_id][0]]
    return units, list(dict.fromkeys(vocab)), context


def _safe_guard_refusal(report: GuardReport) -> str:
    checks = ", ".join(sorted({violation.check for violation in report.violations}))
    return f"Hint withheld by the deterministic contract guard ({checks})."


def _session_job_ids(session_id: str, jobs: JobsRepo) -> list[str]:
    result: list[str] = []
    for job in jobs.list_for_task("proof_guidance"):
        metadata = json.loads(job["metadata_json"] or "{}")
        if metadata.get("socratic_session_id") == session_id:
            result.append(str(job["id"]))
    return list(dict.fromkeys(result))


def _row_to_turn(row: sqlite3.Row, jobs: JobsRepo) -> HintTurn:
    report = GuardReport.model_validate(
        {
            "passed": bool(row["guard_passed"]),
            "violations": json.loads(row["guard_violations_json"] or "[]"),
        }
    )
    job = jobs.get(str(row["job_id"]))
    metadata = json.loads(job["metadata_json"] or "{}") if job is not None else {}
    refusal_reason = metadata.get("socratic_refusal")
    if isinstance(refusal_reason, str):
        return HintTurn(
            turn_id=str(row["id"]),
            level=_as_level(int(row["level"])),
            refusal=str(row["hint_text"]),
            job_id=str(row["job_id"]),
            guard=report,
            context_ids=json.loads(row["retrieval_context_ids_json"] or "[]"),
        )
    if not report.passed:
        return HintTurn(
            turn_id=str(row["id"]),
            level=_as_level(int(row["level"])),
            refusal=_safe_guard_refusal(report),
            job_id=str(row["job_id"]),
            guard=report,
            context_ids=json.loads(row["retrieval_context_ids_json"] or "[]"),
        )
    return HintTurn(
        turn_id=str(row["id"]),
        level=_as_level(int(row["level"])),
        hint_text=str(row["hint_text"]),
        job_id=str(row["job_id"]),
        guard=report,
        context_ids=json.loads(row["retrieval_context_ids_json"] or "[]"),
    )


def list_hint_turns(
    session_id: str,
    *,
    sessions: SocraticSessionsRepo,
    turns: SocraticTurnsRepo,
    jobs: JobsRepo,
) -> list[HintTurn]:
    """Return display-safe turns; failed guard output is never exposed."""

    if sessions.get(session_id) is None:
        raise SocraticError(f"Socratic session not found: {session_id}")
    return [_row_to_turn(row, jobs) for row in turns.list_for_session(session_id)]


def _record_refusal(
    session: sqlite3.Row,
    level: HintLevel,
    state: FrozenContext,
    *,
    deps: SocraticDeps,
) -> HintTurn:
    existing = deps.turns.get_for_level(str(session["id"]), level)
    if existing is not None:
        return _row_to_turn(existing, deps.jobs)
    reason = (
        "Hints require authorized analogous corpus material. "
        "Index and validate ProofUnits and technique cards, then start a new session."
    )
    problem_hash = stable_hash(
        {"statement": session["statement"], "user_progress": session["user_progress"]}
    )
    input_hash = stable_hash(
        {
            "session_id": session["id"],
            "statement_progress_hash": problem_hash,
            "level": level,
            "context_ids": state.context_ids,
            "refusal": state.gate.reason,
        }
    )
    job_key = idempotency_key(
        task_name="proof_guidance",
        input_content_hash=input_hash,
        prompt_version=prompt_version_for(level),
        requested_model_id="",
        generation_parameters={"provider_call_skipped": True, "level": level},
        relevant_config_hash=deps.config.config_hash,
    )
    metadata = _state_metadata(str(session["id"]), level, state, problem_hash)
    metadata.update(
        {
            "provider_call_skipped": True,
            "socratic_refusal": "ungrounded_higher_level",
        }
    )
    job_id, _ = deps.jobs.get_or_create(
        project_id=deps.project_id,
        task_name="proof_guidance",
        idempotency_key=job_key,
        requested_model_id=None,
        prompt_version=prompt_version_for(level),
        config_hash=deps.config.config_hash,
        input_content_hash=input_hash,
        metadata=metadata,
    )
    deps.jobs.merge_metadata(job_id, metadata)
    deps.jobs.finish(job_id, status="succeeded")
    report = GuardReport(passed=True, violations=[])
    turn_id, _ = deps.turns.add(
        session_id=str(session["id"]),
        level=level,
        hint_text=reason,
        job_id=job_id,
        guard_passed=True,
        guard_violations=[],
        retrieval_context_ids=state.context_ids,
    )
    return HintTurn(
        turn_id=turn_id,
        level=level,
        refusal=reason,
        job_id=job_id,
        guard=report,
        context_ids=state.context_ids,
    )


def _cost_pause_turn(
    session_id: str,
    level: HintLevel,
    job_id: str,
    state: FrozenContext,
    *,
    deps: SocraticDeps,
    spent: float,
    estimate: float | None,
    unknown_cost: bool,
) -> HintTurn:
    cap = deps.config.socratic.max_cost_per_session_usd
    deps.jobs.merge_metadata(
        job_id,
        {
            "session_cost_cap_usd": cap,
            "session_known_cost_usd": spent,
            "next_request_estimate_usd": estimate,
            "session_has_unknown_cost": unknown_cost,
            "provider_call_skipped": True,
        },
    )
    deps.jobs.finish(
        job_id,
        status="paused",
        error_code="SessionCostCapExceeded",
        error_message=f"session cost cap ${cap:.6f} would be exceeded",
    )
    deps.sessions.set_status(session_id, "paused")
    return HintTurn(
        level=level,
        refusal=(
            f"Session paused before provider call: the ${cap:.2f} session cost cap "
            "would be exceeded. Raise the cap and request this level again."
        ),
        job_id=job_id,
        guard=GuardReport(passed=True, violations=[]),
        context_ids=state.context_ids,
    )


def _generate_turn(
    session: sqlite3.Row,
    level: HintLevel,
    state: FrozenContext,
    *,
    deps: SocraticDeps,
) -> HintTurn:
    if not state.grounded:
        return _record_refusal(session, level, state, deps=deps)

    units, technique_vocab, context = load_context_material(
        state,
        proof_units=deps.proof_units,
        cards=deps.cards,
        scope=deps.scope,
        connection=deps.connection,
        max_bytes=deps.config.retrieval.context_max_bytes,
        max_tokens=deps.config.retrieval.context_max_tokens,
    )
    if not context:
        return _record_refusal(
            session,
            level,
            replace(state, grounded=False, context_ids=[]),
            deps=deps,
        )
    effective_state = replace(state, context_ids=[str(unit["id"]) for unit in units])
    system, user = render_hint_prompt(
        level,
        statement=str(session["statement"]),
        user_progress=str(session["user_progress"]),
        retrieval_context=context,
        grounded=effective_state.grounded,
    )
    problem_hash = stable_hash(
        {"statement": session["statement"], "user_progress": session["user_progress"]}
    )
    input_hash = stable_hash(
        {
            "session_id": session["id"],
            "statement_progress_hash": problem_hash,
            "level": level,
            "prompt_template_version": prompt_version_for(level),
            "context_ids": effective_state.context_ids,
        }
    )
    metadata = _state_metadata(str(session["id"]), level, effective_state, problem_hash)
    metadata["input_content_hash"] = input_hash
    request = GenerationRequest(
        task="proof_guidance",
        system=system,
        messages=[Message(role="user", content=user)],
        max_tokens=HINT_MAX_TOKENS,
        metadata=metadata,
    )
    decision = deps.engine.decide(
        "proof_guidance",
        deps.scope.collection_name,
        collection_scope=deps.scope,
    )
    model_id = decision.chain[0]
    providers = deps.provider_factory()
    if providers.prompt_version != deps.prompt_version:
        raise ConfigError(
            "Socratic provider registry prompt version must match SocraticDeps.prompt_version"
        )
    job_id, _ = providers.ensure_job(model_id, request)
    session_job_ids = _session_job_ids(str(session["id"]), deps.jobs)
    if job_id not in session_job_ids:
        session_job_ids.append(job_id)
    metadata["socratic_session_job_ids"] = session_job_ids
    deps.jobs.merge_metadata(job_id, metadata)

    spent, unknown_cost = deps.jobs.provider_cost_for_jobs(session_job_ids)
    estimate = deps.engine.estimate_request_cost(model_id, request)
    cap = deps.config.socratic.max_cost_per_session_usd
    if spent >= cap or (estimate is not None and spent + estimate > cap):
        return _cost_pause_turn(
            str(session["id"]),
            level,
            job_id,
            effective_state,
            deps=deps,
            spent=spent,
            estimate=estimate,
            unknown_cost=unknown_cost,
        )

    try:
        generated = generate_with_policy(
            deps.engine,
            providers,
            "proof_guidance",
            request,
            deps.scope.collection_name,
            collection_scope=deps.scope,
        )
    except BudgetExceededError:
        return _cost_pause_turn(
            str(session["id"]),
            level,
            job_id,
            effective_state,
            deps=deps,
            spent=spent,
            estimate=estimate,
            unknown_cost=unknown_cost,
        )
    if generated.job_id is not None and generated.job_id != job_id:
        raise SocraticError("provider result job does not match Socratic hint job")

    hint_text = apply_grounding_notice(generated.text, grounded=effective_state.grounded)
    report = check_contract(
        level,
        hint_text,
        retrieved_units=units,
        technique_vocab=technique_vocab,
    )
    violations = [violation.model_dump(mode="json") for violation in report.violations]
    existing = deps.turns.get_for_level(str(session["id"]), level)
    if existing is None:
        turn_id, _ = deps.turns.add(
            session_id=str(session["id"]),
            level=level,
            hint_text=hint_text,
            job_id=job_id,
            guard_passed=report.passed,
            guard_violations=violations,
            retrieval_context_ids=effective_state.context_ids,
        )
    else:
        turn_id = str(existing["id"])
        deps.turns.replace(
            turn_id,
            hint_text=hint_text,
            job_id=job_id,
            guard_passed=report.passed,
            guard_violations=violations,
            retrieval_context_ids=effective_state.context_ids,
        )
    attempt_list: list[object] = []
    attempt_jobs = [job_id]
    if existing is not None and str(existing["job_id"]) != job_id:
        attempt_jobs.insert(0, str(existing["job_id"]))
    for attempt_job_id in attempt_jobs:
        attempt_job = deps.jobs.get(attempt_job_id)
        attempt_metadata = (
            json.loads(attempt_job["metadata_json"] or "{}") if attempt_job is not None else {}
        )
        attempts = attempt_metadata.get("guard_attempts", [])
        if isinstance(attempts, list):
            attempt_list.extend(attempts)
    attempt_list.append(report.model_dump(mode="json"))
    deps.jobs.merge_metadata(
        job_id,
        {
            **metadata,
            "guard_attempts": attempt_list,
            "guard_passed": report.passed,
            "hint_withheld": not report.passed,
            "provider_record_id": generated.record_id,
        },
    )
    deps.sessions.set_status(str(session["id"]), "active")
    return HintTurn(
        turn_id=turn_id,
        level=level,
        hint_text=hint_text if report.passed else None,
        refusal=None if report.passed else _safe_guard_refusal(report),
        job_id=job_id,
        guard=report,
        context_ids=effective_state.context_ids,
    )


def start_session(statement: str, user_progress: str, *, deps: SocraticDeps) -> SessionStart:
    _validate_deps(deps)
    statement = statement.strip()
    user_progress = user_progress.strip()
    if not statement:
        raise SocraticError("a Socratic session requires a non-empty statement")
    state = resolve_frozen_context(
        statement,
        user_progress,
        fusion=deps.fusion,
        proof_units=deps.proof_units,
        scope=deps.scope,
    )
    session_id = deps.sessions.create(
        project_id=deps.project_id,
        statement=statement,
        user_progress=user_progress,
        collection=deps.scope.collection_name,
    )
    session = deps.sessions.get(session_id)
    if session is None:
        raise SocraticError(f"failed to persist Socratic session {session_id}")
    first_turn = _generate_turn(session, 1, state, deps=deps)
    return SessionStart(
        session_id=session_id,
        grounded=state.grounded,
        gate=state.gate,
        first_turn=first_turn,
    )


def request_hint(
    session_id: str,
    *,
    deps: SocraticDeps,
    level: HintLevel | None = None,
) -> HintTurn:
    _validate_deps(deps)
    session = deps.sessions.get(session_id)
    if session is None:
        raise SocraticError(f"Socratic session not found: {session_id}")
    if session["status"] in {"unblocked", "closed"}:
        raise SocraticError(f"session {session_id} is {session['status']} and cannot serve hints")

    rows = deps.turns.list_for_session(session_id)
    served = [
        int(row["level"])
        for row in rows
        if _row_to_turn(row, deps.jobs).hint_text is not None and bool(row["guard_passed"])
    ]
    highest = max(served, default=0)
    target = _as_level(level if level is not None else highest + 1)
    if target > deps.config.socratic.levels_max:
        raise SocraticError(
            f"requested N{target} exceeds configured levels_max={deps.config.socratic.levels_max}"
        )
    if target > highest + deps.config.socratic.max_level_step:
        raise SocraticError(
            f"strict escalation permits at most N{highest + 1}; requested N{target}"
        )

    existing = deps.turns.get_for_level(session_id, target)
    if existing is not None:
        existing_turn = _row_to_turn(existing, deps.jobs)
        # A passed hint or a deterministic refusal is idempotent. A failed guard
        # can be retried only by a new explicit command invocation.
        job = deps.jobs.get(existing_turn.job_id)
        metadata = json.loads(job["metadata_json"] or "{}") if job is not None else {}
        if existing_turn.guard.passed or metadata.get("socratic_refusal"):
            return existing_turn

    state = _load_frozen_context(session_id, deps)
    return _generate_turn(session, target, state, deps=deps)


def mark_unblocked(
    session_id: str,
    level: HintLevel,
    *,
    deps: SocraticDeps,
    note: str | None = None,
) -> None:
    _validate_deps(deps)
    session = deps.sessions.get(session_id)
    if session is None:
        raise SocraticError(f"Socratic session not found: {session_id}")
    row = deps.turns.get_for_level(session_id, level)
    if row is None or _row_to_turn(row, deps.jobs).hint_text is None:
        raise SocraticError(f"session {session_id} has no displayed N{level} hint")
    deps.sessions.mark_unblocked(session_id, level, note)
