"""Resumable, guarded Socratic hint evaluation (ADR-029)."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from paper_rag.collection_scope import CollectionScope
from paper_rag.config import AppConfig, canonical_json, stable_hash
from paper_rag.db import (
    EvaluationExamplesRepo,
    EvaluationRunsRepo,
    ProofUnitsRepo,
    TechniqueCardsRepo,
)
from paper_rag.errors import ConfigError, EvalError
from paper_rag.eval.importer import dataset_parts
from paper_rag.eval.runner import _git_commit, _load_examples
from paper_rag.eval.schemas import HintProblemExample
from paper_rag.policy import PolicyEngine, generate_with_policy
from paper_rag.providers import GenerationRequest, Message, ProviderRegistry
from paper_rag.retrieval import FusionDeps
from paper_rag.socratic.contracts import HINT_PROMPT_VERSION, HintLevel, prompt_version_for
from paper_rag.socratic.engine import (
    HINT_MAX_TOKENS,
    load_context_material,
    resolve_frozen_context,
)
from paper_rag.socratic.guard import GuardReport, check_contract
from paper_rag.socratic.prompts import apply_grounding_notice, render_hint_prompt

logger = logging.getLogger(__name__)

_TASK_NAME = "socratic-hints"
_SIGNAL = "model_output"
_UNGROUNDED_REFUSAL = (
    "Higher-level hints require grounded analogous corpus material. "
    "Index and validate ProofUnits and technique cards, then run the evaluation again."
)


@dataclass(frozen=True)
class SocraticEvalDeps:
    fusion: FusionDeps
    examples_repo: EvaluationExamplesRepo
    runs_repo: EvaluationRunsRepo
    config: AppConfig
    engine: PolicyEngine
    provider_factory: Callable[[], ProviderRegistry]
    proof_units: ProofUnitsRepo
    cards: TechniqueCardsRepo
    scope: CollectionScope
    connection: sqlite3.Connection
    split: str = "dev"
    prompt_version: str = HINT_PROMPT_VERSION
    repo_root: Path | None = None


def _as_level(value: int) -> HintLevel:
    if value not in (1, 2, 3, 4):
        raise EvalError(f"Socratic evaluation level must be between 1 and 4, got {value}")
    return cast(HintLevel, value)


def _requested_levels(
    example: HintProblemExample,
    levels: list[HintLevel] | None,
) -> list[HintLevel]:
    if levels is not None:
        return levels
    return [_as_level(example.payload.requested_level)]


def _matrix_identity(levels: list[HintLevel] | None) -> dict[str, object]:
    if levels is None:
        return {"levels_mode": "dataset_payload"}
    return {"levels_mode": "explicit", "levels": levels}


def _candidate_id(run_id: int, example_id: str, model_id: str, level: HintLevel) -> str:
    return (
        "candidate-"
        + stable_hash(
            {
                "run_id": run_id,
                "example_id": example_id,
                "model_id": model_id,
                "hint_level": level,
            }
        )[:16]
    )


def _empty_usage() -> dict[str, float | int]:
    return {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}


def _guard_summary(
    counts: dict[str, dict[int, dict[str, int]]],
) -> dict[str, dict[str, dict[str, float | int]]]:
    result: dict[str, dict[str, dict[str, float | int]]] = {}
    for model_id, by_level in sorted(counts.items()):
        result[model_id] = {}
        for level, values in sorted(by_level.items()):
            checked = values["checked"]
            violations = values["violations"]
            result[model_id][f"N{level}"] = {
                "checked": checked,
                "violations": violations,
                "rate": violations / checked if checked else 0.0,
            }
    return result


def _safe_metadata(
    *,
    status: str,
    model_id: str,
    level: HintLevel,
    input_hash: str,
    context_ids: list[str],
    grounded: bool,
    gate: dict[str, object],
    guard: GuardReport | None = None,
) -> dict[str, object]:
    return {
        "status": status,
        "requested_model_id": model_id,
        "hint_level": level,
        "input_hash": input_hash,
        "context_ids": context_ids,
        "grounded": grounded,
        "gate": gate,
        "guard_report": guard.model_dump(mode="json") if guard is not None else None,
        "guard_passed": guard.passed if guard is not None else None,
        "prompt_version": prompt_version_for(level),
        "fallback_used": False,
    }


def _add_result(
    *,
    deps: SocraticEvalDeps,
    run_id: int,
    example_id: str,
    model_id: str,
    level: HintLevel,
    metadata: dict[str, object],
) -> None:
    deps.runs_repo.add_result(
        run_id=run_id,
        example_id=example_id,
        rank=None,
        candidate_id=_candidate_id(run_id, example_id, model_id, level),
        candidate_source_id=None,
        score=None,
        signal=_SIGNAL,
        metadata=metadata,
    )


def _validate_inputs(
    model_ids: list[str], levels: list[HintLevel] | None, deps: SocraticEvalDeps
) -> None:
    if not model_ids:
        raise EvalError("socratic-hints evaluation requires at least one model")
    if len(model_ids) != len(set(model_ids)):
        raise EvalError("socratic-hints evaluation model ids must be unique")
    unknown = sorted(set(model_ids) - set(deps.config.models))
    if unknown:
        raise EvalError(f"unknown evaluation models: {unknown}")
    if levels is not None:
        if not levels:
            raise EvalError("explicit Socratic evaluation levels cannot be empty")
        checked = [_as_level(int(level)) for level in levels]
        if len(checked) != len(set(checked)):
            raise EvalError("Socratic evaluation levels must be unique")
    if deps.config.config_hash != deps.engine.config.config_hash:
        raise ConfigError("SocraticEvalDeps config must match PolicyEngine config")
    if deps.prompt_version != HINT_PROMPT_VERSION:
        raise ConfigError(
            f"unsupported Socratic evaluation prompt version {deps.prompt_version!r}; "
            f"expected {HINT_PROMPT_VERSION!r}"
        )


def run_socratic_hints(
    dataset_id: str,
    model_ids: list[str],
    *,
    deps: SocraticEvalDeps,
    levels: list[HintLevel] | None = None,
) -> int:
    """Generate one guarded row per ``(example, model, level)`` evaluation tuple."""

    _validate_inputs(model_ids, levels, deps)
    dataset_name, dataset_version = dataset_parts(dataset_id)
    loaded = _load_examples(deps.examples_repo, dataset_name, dataset_version, deps.split)
    if not all(isinstance(example, HintProblemExample) for example in loaded):
        raise EvalError("socratic-hints evaluation requires hint_problem examples")
    examples = [example for example in loaded if isinstance(example, HintProblemExample)]
    # Validate payload-selected levels before creating a run.
    for example in examples:
        _requested_levels(example, levels)

    matrix = _matrix_identity(levels)
    notes = canonical_json(matrix)
    resumable = deps.runs_repo.find_resumable(
        dataset_name,
        dataset_version,
        _TASK_NAME,
        deps.config.config_hash,
        deps.prompt_version,
        deps.split,
    )
    if resumable is not None and (
        json.loads(resumable["requested_models_json"] or "[]") != model_ids
        or resumable["notes"] != notes
    ):
        resumable = None
    run_id = (
        int(resumable["id"])
        if resumable is not None
        else deps.runs_repo.create(
            dataset_name=dataset_name,
            dataset_version=dataset_version,
            task_name=_TASK_NAME,
            config_hash=deps.config.config_hash,
            prompt_version=deps.prompt_version,
            requested_models=model_ids,
            fallback_disabled=True,
            notes=notes,
            split=deps.split,
            git_commit=_git_commit(deps.repo_root),
        )
    )

    completed: set[tuple[str, str, int]] = set()
    effective_models: set[str] = set()
    input_hashes: set[str] = set()
    context_ids: set[str] = set()
    usage: dict[str, dict[str, float | int]] = defaultdict(_empty_usage)
    guard_counts: dict[str, dict[int, dict[str, int]]] = defaultdict(
        lambda: defaultdict(lambda: {"checked": 0, "violations": 0})
    )
    mismatches = 0
    successful_outputs = 0
    failures = 0
    refusals = 0
    providers: ProviderRegistry | None = None

    def provider_registry() -> ProviderRegistry:
        nonlocal providers
        if providers is None:
            candidate = deps.provider_factory()
            if candidate.prompt_version != deps.prompt_version:
                raise ConfigError(
                    "Socratic evaluation provider registry prompt version must match "
                    "SocraticEvalDeps.prompt_version"
                )
            providers = candidate
        return providers

    def account(metadata: dict[str, object], example_id: str) -> None:
        nonlocal mismatches, successful_outputs, failures, refusals
        requested = metadata.get("requested_model_id")
        raw_level = metadata.get("hint_level")
        if not isinstance(requested, str) or not isinstance(raw_level, int):
            return
        completed.add((example_id, requested, raw_level))
        if isinstance(metadata.get("input_hash"), str):
            input_hashes.add(str(metadata["input_hash"]))
        raw_context = metadata.get("context_ids")
        if isinstance(raw_context, list):
            context_ids.update(str(value) for value in raw_context)
        effective = metadata.get("effective_model_id")
        if isinstance(effective, str):
            effective_models.add(effective)
        status = metadata.get("status")
        if status == "error":
            failures += 1
        elif status == "refused":
            refusals += 1
        else:
            successful_outputs += 1
        if metadata.get("model_mismatch") is True:
            mismatches += 1
        if status in {"ok", "invalid"}:
            values = usage[requested]
            input_tokens = metadata.get("input_tokens")
            output_tokens = metadata.get("output_tokens")
            estimated_cost = metadata.get("estimated_cost_usd")
            values["calls"] += 1
            values["input_tokens"] += (
                int(input_tokens) if isinstance(input_tokens, (int, float)) else 0
            )
            values["output_tokens"] += (
                int(output_tokens) if isinstance(output_tokens, (int, float)) else 0
            )
            values["cost_usd"] += (
                float(estimated_cost) if isinstance(estimated_cost, (int, float)) else 0.0
            )
            report = metadata.get("guard_report")
            if isinstance(report, dict):
                counts = guard_counts[requested][raw_level]
                counts["checked"] += 1
                if report.get("passed") is False:
                    counts["violations"] += 1

    for row in deps.runs_repo.results(run_id):
        account(json.loads(row["metadata_json"] or "{}"), str(row["evaluation_example_id"]))

    started = time.perf_counter()
    for example in examples:
        example_levels = _requested_levels(example, levels)
        pending = [
            (model_id, level)
            for model_id in model_ids
            for level in example_levels
            if (example.id, model_id, level) not in completed
        ]
        if not pending:
            continue

        try:
            state = resolve_frozen_context(
                example.payload.statement,
                example.payload.user_progress,
                fusion=deps.fusion,
                proof_units=deps.proof_units,
                scope=deps.scope,
            )
            units, technique_vocab, context = load_context_material(
                state,
                proof_units=deps.proof_units,
                cards=deps.cards,
                scope=deps.scope,
                connection=deps.connection,
                max_bytes=deps.config.retrieval.context_max_bytes,
                max_tokens=deps.config.retrieval.context_max_tokens,
            )
        except Exception as exc:  # noqa: BLE001 - isolate one evaluation example
            logger.exception("Socratic evaluation retrieval failed: %s", example.id)
            for model_id, level in pending:
                input_hash = stable_hash(
                    {
                        "example": example.model_dump(mode="json"),
                        "hint_level": level,
                        "prompt_version": prompt_version_for(level),
                        "retrieval_error": type(exc).__name__,
                    }
                )
                metadata = _safe_metadata(
                    status="error",
                    model_id=model_id,
                    level=level,
                    input_hash=input_hash,
                    context_ids=[],
                    grounded=False,
                    gate={},
                )
                metadata.update({"error": type(exc).__name__, "error_message": str(exc)})
                _add_result(
                    deps=deps,
                    run_id=run_id,
                    example_id=example.id,
                    model_id=model_id,
                    level=level,
                    metadata=metadata,
                )
                account(metadata, example.id)
            continue

        gate = state.gate.model_dump(mode="json")
        serialized_context_ids = [str(unit["id"]) for unit in units]
        effective_grounded = state.grounded and bool(context) and bool(serialized_context_ids)
        for model_id, level in pending:
            system, user = render_hint_prompt(
                level,
                statement=example.payload.statement,
                user_progress=example.payload.user_progress,
                retrieval_context=context,
                grounded=effective_grounded,
            )
            input_hash = stable_hash(
                {
                    "example_id": example.id,
                    "statement_progress_hash": stable_hash(
                        {
                            "statement": example.payload.statement,
                            "user_progress": example.payload.user_progress,
                        }
                    ),
                    "hint_level": level,
                    "prompt_version": prompt_version_for(level),
                    "context_ids": serialized_context_ids,
                }
            )
            metadata = _safe_metadata(
                status="running",
                model_id=model_id,
                level=level,
                input_hash=input_hash,
                context_ids=serialized_context_ids,
                grounded=effective_grounded,
                gate=gate,
            )
            if not effective_grounded and level >= 2:
                refusal_guard = GuardReport(passed=True, violations=[])
                metadata.update(
                    {
                        "status": "refused",
                        "output": _UNGROUNDED_REFUSAL,
                        "guard_report": refusal_guard.model_dump(mode="json"),
                        "guard_passed": True,
                        "provider_call_skipped": True,
                        "refusal": "ungrounded_higher_level",
                    }
                )
                _add_result(
                    deps=deps,
                    run_id=run_id,
                    example_id=example.id,
                    model_id=model_id,
                    level=level,
                    metadata=metadata,
                )
                account(metadata, example.id)
                continue

            request = GenerationRequest(
                task="proof_guidance",
                system=system,
                messages=[Message(role="user", content=user)],
                max_tokens=HINT_MAX_TOKENS,
                metadata={
                    "input_content_hash": input_hash,
                    "retrieval_context_ids": serialized_context_ids,
                    "hint_level": level,
                    "prompt_template_version": prompt_version_for(level),
                    "grounded": effective_grounded,
                    "gate_decision": gate,
                    "evaluation_run_id": run_id,
                    "evaluation_example_id": example.id,
                },
            )
            try:
                generated = generate_with_policy(
                    deps.engine,
                    provider_registry(),
                    "proof_guidance",
                    request,
                    deps.scope.collection_name,
                    requested_model_id=model_id,
                    collection_scope=deps.scope,
                )
                hint_text = apply_grounding_notice(generated.text, grounded=effective_grounded)
                report = check_contract(
                    level,
                    hint_text,
                    retrieved_units=units,
                    technique_vocab=technique_vocab,
                )
                mismatch = generated.model_id != generated.requested_model_id
                invalid_reasons = [
                    reason
                    for reason, applies in (
                        ("requested_effective_model_mismatch", mismatch),
                        ("guard_violation", not report.passed),
                    )
                    if applies
                ]
                metadata.update(
                    {
                        "status": "invalid" if invalid_reasons else "ok",
                        "invalid_reasons": invalid_reasons,
                        "output": hint_text,
                        "effective_model_id": generated.model_id,
                        "provider": generated.provider,
                        "record_id": generated.record_id,
                        "job_id": generated.job_id,
                        "input_tokens": generated.input_tokens,
                        "output_tokens": generated.output_tokens,
                        "estimated_cost_usd": generated.estimated_cost_usd,
                        "latency_ms": generated.latency_ms,
                        "model_mismatch": mismatch,
                        "guard_report": report.model_dump(mode="json"),
                        "guard_passed": report.passed,
                    }
                )
            except Exception as exc:  # noqa: BLE001 - isolate one model/level tuple
                logger.exception(
                    "Socratic evaluation generation failed: example=%s model=%s level=N%s",
                    example.id,
                    model_id,
                    level,
                )
                metadata.update(
                    {
                        "status": "error",
                        "error": type(exc).__name__,
                        "error_message": str(exc),
                    }
                )
            _add_result(
                deps=deps,
                run_id=run_id,
                example_id=example.id,
                model_id=model_id,
                level=level,
                metadata=metadata,
            )
            account(metadata, example.id)

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    requested_outputs = sum(len(_requested_levels(example, levels)) for example in examples) * len(
        model_ids
    )
    summary = {
        "examples": len(examples),
        "requested_outputs": requested_outputs,
        "successful_outputs": successful_outputs,
        "refusals": refusals,
        "failures": failures,
        "model_mismatches": mismatches,
        "guard_violation_rates": _guard_summary(guard_counts),
    }
    status = "invalid" if mismatches else ("failed" if successful_outputs == 0 else "ok")
    total_cost = sum(float(values["cost_usd"]) for values in usage.values())
    deps.runs_repo.finish(
        run_id,
        status=status,
        summary_metrics_json=json.dumps(summary, sort_keys=True),
        effective_models=sorted(effective_models),
        input_hashes=sorted(input_hashes),
        retrieval_context_ids=sorted(context_ids),
        usage=dict(usage),
        estimated_cost_usd=total_cost,
        latency_ms=elapsed_ms,
    )
    return run_id
