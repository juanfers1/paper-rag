"""Persisted, resumable evaluation for local retrieval fusion (ADR-022)."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from paper_rag.collection_scope import CollectionScope
from paper_rag.config import PARSER_VERSION, AppConfig, stable_hash
from paper_rag.db import (
    EvaluationExamplesRepo,
    EvaluationRunsRepo,
    ProofUnitsRepo,
    RetrievalResultInput,
)
from paper_rag.errors import EvalError
from paper_rag.eval.importer import dataset_parts
from paper_rag.eval.metrics import compute_retrieval_metrics
from paper_rag.eval.runner import _git_commit, _load_examples, _query_text
from paper_rag.eval.schemas import AnalogyEvaluation, AnalogyExample, AnalogyExampleV1
from paper_rag.retrieval import Candidate, FusionDeps, SignalHit, fused_retrieve, normalize

logger = logging.getLogger(__name__)

FUSION_PROMPT_VERSION = "retrieval-fusion-v0"


@dataclass(frozen=True)
class FusionEvalDeps:
    fusion: FusionDeps
    examples_repo: EvaluationExamplesRepo
    runs_repo: EvaluationRunsRepo
    config: AppConfig
    scope: CollectionScope
    split: str = "dev"
    prompt_version: str = FUSION_PROMPT_VERSION
    repo_root: Path | None = None


def _candidate_for_hit(hit: SignalHit, proof_units: ProofUnitsRepo) -> Candidate | None:
    candidates = normalize([hit], proof_units=proof_units)
    return candidates[0] if candidates else None


def _validated_candidate_unit(
    candidate: Candidate, proof_units: ProofUnitsRepo
) -> sqlite3.Row | None:
    unit = proof_units.get(candidate.candidate_id)
    if (
        unit is None
        or unit["status"] != "validated"
        or str(unit["paper_id"]) != candidate.paper_id
    ):
        return None
    return unit


def _candidate_texts(
    candidate: Candidate,
    *,
    hits: list[SignalHit],
    proof_units: ProofUnitsRepo,
) -> list[str]:
    unit = _validated_candidate_unit(candidate, proof_units)
    if unit is not None:
        return [f"{unit['statement_text']}\n{unit['proof_text']}"]
    texts: list[str] = []
    for hit in hits:
        normalized = _candidate_for_hit(hit, proof_units)
        if (
            normalized is not None
            and normalized.candidate_id == candidate.candidate_id
            and normalized.paper_id == candidate.paper_id
            and hit.paper_id == candidate.paper_id
        ):
            texts.append(hit.text)
    return texts


def _positive_candidate_match(
    example: AnalogyEvaluation,
    candidate: Candidate,
    *,
    hits: list[SignalHit],
    proof_units: ProofUnitsRepo,
) -> bool:
    if example.no_match:
        return False
    if isinstance(example, AnalogyExampleV1):
        return _validated_candidate_unit(candidate, proof_units) is not None and (
            candidate.candidate_id in {source.proof_id for source in example.relevant_sources}
        )
    texts = _candidate_texts(candidate, hits=hits, proof_units=proof_units)
    for source in example.relevant_sources:
        if source.paper_id != candidate.paper_id:
            continue
        if source.span_hint is None:
            return True
        if any(source.span_hint.casefold() in text.casefold() for text in texts):
            return True
    return False


def _candidate_parser_version(
    candidate: Candidate,
    *,
    hits: list[SignalHit],
    proof_units: ProofUnitsRepo,
) -> str:
    unit = _validated_candidate_unit(candidate, proof_units)
    if unit is not None:
        return str(unit["parser_version"])
    versions = {
        hit.parser_version
        for hit in hits
        if (normalized := _candidate_for_hit(hit, proof_units)) is not None
        and normalized.candidate_id == candidate.candidate_id
        and normalized.paper_id == candidate.paper_id
        and hit.paper_id == candidate.paper_id
    }
    return sorted(versions)[0] if versions else PARSER_VERSION


def _example_rows(
    example: AnalogyEvaluation,
    *,
    deps: FusionEvalDeps,
) -> list[RetrievalResultInput]:
    result = fused_retrieve(_query_text(example), deps=deps.fusion, scope=deps.scope)
    all_hits = [hit for ranklist in result.ranklists.values() for hit in ranklist]
    rows: list[RetrievalResultInput] = []
    seen_carriers: set[tuple[str, str]] = set()
    for signal, ranklist in result.ranklists.items():
        for hit in ranklist:
            carrier_id = hit.proof_id or hit.chunk_id
            if carrier_id is None or (signal, carrier_id) in seen_carriers:
                continue
            seen_carriers.add((signal, carrier_id))
            candidate = _candidate_for_hit(hit, deps.fusion.proof_units)
            rows.append(
                RetrievalResultInput(
                    example_id=example.id,
                    rank=hit.rank,
                    candidate_id=carrier_id,
                    candidate_source_id=hit.paper_id,
                    score=hit.score,
                    signal=signal,
                    metadata={
                        "end_index": hit.start_index + len(hit.text),
                        "fallback_used": False,
                        "no_match": example.no_match,
                        "normalized_candidate_id": (
                            candidate.candidate_id if candidate is not None else None
                        ),
                        "parser_version": hit.parser_version,
                        "positive_match": (
                            _positive_candidate_match(
                                example,
                                candidate,
                                hits=[hit],
                                proof_units=deps.fusion.proof_units,
                            )
                            if candidate is not None
                            else False
                        ),
                        "start_index": hit.start_index,
                    },
                )
            )

    gate_metadata = result.gate.model_dump(mode="json")
    gate_config = deps.config.retrieval.gate.model_dump(mode="json")
    fusion_config = deps.config.retrieval.fusion.model_dump(mode="json")
    observe_mode = bool(
        gate_config["enabled"]
        and gate_config["min_fused_score"] == 0.0
        and gate_config["min_signals"] == 1
    )
    if not result.candidates:
        rows.append(
            RetrievalResultInput(
                example_id=example.id,
                rank=None,
                candidate_id=f"abstain:{example.id}",
                candidate_source_id=None,
                score=None,
                signal="rrf",
                metadata={
                    "abstained": True,
                    "experimental_gate": True,
                    "fallback_used": False,
                    "fusion_config": fusion_config,
                    "gate": gate_metadata,
                    "gate_config": gate_config,
                    "gate_observe_mode": observe_mode,
                    "no_match": example.no_match,
                    "parser_version": PARSER_VERSION,
                },
            )
        )
        return rows

    for rank, candidate in enumerate(result.candidates, start=1):
        rows.append(
            RetrievalResultInput(
                example_id=example.id,
                rank=rank,
                candidate_id=candidate.candidate_id,
                candidate_source_id=candidate.paper_id,
                score=candidate.fused_score,
                signal="rrf",
                metadata={
                    "abstained": result.gate.abstain,
                    "experimental_gate": True,
                    "fallback_used": False,
                    "fusion_config": fusion_config,
                    "gate": gate_metadata,
                    "gate_config": gate_config,
                    "gate_observe_mode": observe_mode,
                    "no_match": example.no_match,
                    "parser_version": _candidate_parser_version(
                        candidate,
                        hits=all_hits,
                        proof_units=deps.fusion.proof_units,
                    ),
                    "per_signal_rank": candidate.per_signal_rank,
                    "positive_match": _positive_candidate_match(
                        example,
                        candidate,
                        hits=all_hits,
                        proof_units=deps.fusion.proof_units,
                    ),
                },
            )
        )
    return rows


def _summary(
    examples: list[AnalogyEvaluation],
    rows: list[sqlite3.Row],
    *,
    config: AppConfig,
) -> dict[str, object]:
    rrf_rows = [row for row in rows if row["signal"] == "rrf"]
    metrics = compute_retrieval_metrics(examples, rrf_rows)
    contribution_counts = {signal: 0 for signal in config.retrieval.fusion.signals}
    fused_candidates = 0
    abstained_examples: set[str] = set()
    for row in rrf_rows:
        metadata = json.loads(row["metadata_json"] or "{}")
        if metadata.get("error"):
            continue
        gate = metadata.get("gate", {})
        if gate.get("abstain"):
            abstained_examples.add(str(row["evaluation_example_id"]))
        if row["rank"] is None:
            continue
        fused_candidates += 1
        for signal in metadata.get("per_signal_rank", {}):
            if signal in contribution_counts:
                contribution_counts[signal] += 1
    contributions = {
        signal: count / fused_candidates if fused_candidates else 0.0
        for signal, count in contribution_counts.items()
    }
    gate_config = config.retrieval.gate.model_dump(mode="json")
    return {
        **metrics.model_dump(mode="json"),
        "experimental_gate": True,
        "fusion_config": config.retrieval.fusion.model_dump(mode="json"),
        "gate_abstentions": len(abstained_examples),
        "gate_config": gate_config,
        "gate_observe_mode": bool(
            gate_config["enabled"]
            and gate_config["min_fused_score"] == 0.0
            and gate_config["min_signals"] == 1
        ),
        "parser_version": PARSER_VERSION,
        "per_signal_contribution": contributions,
    }


def run_retrieval_fusion(dataset_id: str, *, deps: FusionEvalDeps) -> int:
    """Run and persist the three local signals, RRF, and experimental gate."""

    dataset_name, dataset_version = dataset_parts(dataset_id)
    loaded = _load_examples(deps.examples_repo, dataset_name, dataset_version, deps.split)
    if not all(isinstance(example, (AnalogyExample, AnalogyExampleV1)) for example in loaded):
        raise EvalError("retrieval fusion requires analogy examples")
    examples: list[AnalogyEvaluation] = [
        example for example in loaded if isinstance(example, (AnalogyExample, AnalogyExampleV1))
    ]
    resumable = deps.runs_repo.find_resumable(
        dataset_name,
        dataset_version,
        "retrieval-fusion",
        deps.config.config_hash,
        deps.prompt_version,
        deps.split,
    )
    run_id = (
        int(resumable["id"])
        if resumable is not None
        else deps.runs_repo.create(
            dataset_name=dataset_name,
            dataset_version=dataset_version,
            task_name="retrieval-fusion",
            config_hash=deps.config.config_hash,
            prompt_version=deps.prompt_version,
            requested_models=[],
            fallback_disabled=True,
            notes="EXPERIMENTAL relevance gate; thresholds are declarative",
            split=deps.split,
            git_commit=_git_commit(deps.repo_root),
        )
    )
    completed = deps.runs_repo.example_ids_with_results(run_id)
    input_hashes: list[str] = []
    started = time.perf_counter()
    for example in examples:
        input_hashes.append(stable_hash(example.model_dump(mode="json")))
        if example.id in completed:
            continue
        try:
            rows = _example_rows(example, deps=deps)
        except Exception as exc:  # noqa: BLE001 - isolate one eval example
            logger.exception("fusion retrieval example failed: %s", example.id)
            rows = [
                RetrievalResultInput(
                    example_id=example.id,
                    rank=None,
                    candidate_id=f"error:{example.id}",
                    candidate_source_id=None,
                    score=None,
                    signal="rrf",
                    metadata={
                        "error": type(exc).__name__,
                        "error_message": str(exc),
                        "fallback_used": False,
                        "no_match": example.no_match,
                    },
                )
            ]
        deps.runs_repo.add_results(run_id=run_id, rows=rows)

    persisted = deps.runs_repo.results(run_id)
    summary = _summary(examples, persisted, config=deps.config)
    context_ids = sorted(
        {
            str(row["candidate_id"])
            for row in persisted
            if row["signal"] == "rrf"
            and row["rank"] is not None
            and row["candidate_id"] is not None
        }
    )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    status = "failed" if summary["failures"] == len(examples) else "ok"
    deps.runs_repo.finish(
        run_id,
        status=status,
        summary_metrics_json=json.dumps(summary, sort_keys=True),
        input_hashes=sorted(set(input_hashes)),
        retrieval_context_ids=context_ids,
        usage={},
        estimated_cost_usd=0.0,
        latency_ms=elapsed_ms,
    )
    return run_id
