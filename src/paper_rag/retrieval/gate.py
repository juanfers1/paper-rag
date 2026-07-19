"""EXPERIMENTAL relevance and abstention gate (ADR-021).

Threshold sweeps are descriptive only. They never modify configuration or present
abstention as a calibrated final metric.
"""

from __future__ import annotations

import json
import sqlite3

from pydantic import BaseModel, ConfigDict, Field

from paper_rag.config import GateConfig
from paper_rag.db import EvaluationRunsRepo
from paper_rag.errors import EvalError
from paper_rag.retrieval.candidates import Candidate

EXPERIMENTAL_GATE_WARNING = (
    "No presentar la abstención como métrica calibrada definitiva en esta fase."
)


class GateDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    abstain: bool
    reason: str
    top_score: float = Field(ge=0.0)
    supporting_signals: int = Field(ge=0)


class GateCalibrationPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_signals: int = Field(ge=1, le=3)
    min_fused_score: float = Field(ge=0.0)
    no_match_detection_rate: float = Field(ge=0.0, le=1.0)
    answerable_retention_rate: float = Field(ge=0.0, le=1.0)
    balanced_accuracy: float = Field(ge=0.0, le=1.0)
    no_match_cases: int = Field(ge=0)
    answerable_cases: int = Field(ge=0)


class GateCalibration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: int = Field(gt=0)
    points: list[GateCalibrationPoint]
    examples: int = Field(gt=0)


def evaluate_gate(candidates: list[Candidate], cfg: GateConfig) -> GateDecision:
    """Apply the experimental v0 threshold rule to the top fused candidate."""

    top_score = candidates[0].fused_score if candidates else 0.0
    supporting_signals = len(candidates[0].per_signal_rank) if candidates else 0
    if not cfg.enabled:
        return GateDecision(
            abstain=False,
            reason="experimental_gate_disabled",
            top_score=top_score,
            supporting_signals=supporting_signals,
        )
    if not candidates:
        return GateDecision(
            abstain=True,
            reason="no_candidates",
            top_score=0.0,
            supporting_signals=0,
        )
    below_score = top_score < cfg.min_fused_score
    below_signals = supporting_signals < cfg.min_signals
    if below_score and below_signals:
        reason = "below_score_and_signal_thresholds"
    elif below_score:
        reason = "below_fused_score_threshold"
    elif below_signals:
        reason = "insufficient_supporting_signals"
    else:
        reason = "accepted"
    return GateDecision(
        abstain=below_score or below_signals,
        reason=reason,
        top_score=top_score,
        supporting_signals=supporting_signals,
    )


def _deciles(values: list[float]) -> list[float]:
    ordered = sorted(values)
    if not ordered:
        return []
    last = len(ordered) - 1
    return sorted({ordered[round(last * decile / 10)] for decile in range(11)})


def _calibration_examples(
    rows: list[sqlite3.Row],
) -> list[tuple[bool, float, int]]:
    grouped: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        if row["signal"] == "rrf":
            grouped.setdefault(str(row["evaluation_example_id"]), []).append(row)
    examples: list[tuple[bool, float, int]] = []
    for example_id, example_rows in sorted(grouped.items()):
        metadata_rows = [json.loads(row["metadata_json"] or "{}") for row in example_rows]
        if any(metadata.get("error") for metadata in metadata_rows):
            continue
        labels = [metadata["no_match"] for metadata in metadata_rows if "no_match" in metadata]
        if not labels:
            raise EvalError(f"fusion result {example_id} does not record no_match")
        ranked = [
            (row, metadata)
            for row, metadata in zip(example_rows, metadata_rows, strict=True)
            if row["rank"] is not None
        ]
        if ranked:
            top_row, top_metadata = min(ranked, key=lambda item: int(item[0]["rank"]))
            score = float(top_row["score"] or 0.0)
            ranks = top_metadata.get("per_signal_rank", {})
            supporting_signals = len(ranks)
        else:
            gate = metadata_rows[0].get("gate", {})
            score = float(gate.get("top_score", 0.0))
            supporting_signals = int(gate.get("supporting_signals", 0))
        examples.append((bool(labels[0]), score, supporting_signals))
    return examples


def calibrate_gate(run_id: int, *, runs_repo: EvaluationRunsRepo) -> GateCalibration:
    """Sweep the prescribed dev-run grid without changing configured thresholds."""

    run = runs_repo.get(run_id)
    if run is None:
        raise EvalError(f"evaluation run not found: {run_id}")
    if run["task_name"] != "retrieval-fusion":
        raise EvalError(f"run {run_id} is not a retrieval-fusion run")
    if run["split"] != "dev":
        raise EvalError(f"gate calibration requires a dev-split run, got {run['split']}")
    if run["status"] == "running":
        raise EvalError(f"gate calibration requires a completed run, got running run {run_id}")
    examples = _calibration_examples(runs_repo.results(run_id))
    if not examples:
        raise EvalError(f"run {run_id} has no usable fused results")
    thresholds = _deciles([score for _, score, _ in examples])
    no_match_cases = sum(no_match for no_match, _, _ in examples)
    answerable_cases = len(examples) - no_match_cases
    points: list[GateCalibrationPoint] = []
    for min_signals in (1, 2, 3):
        for min_score in thresholds:
            decisions = [
                score < min_score or signals < min_signals for _, score, signals in examples
            ]
            detected = sum(
                no_match and abstain
                for (no_match, _, _), abstain in zip(examples, decisions, strict=True)
            )
            retained = sum(
                not no_match and not abstain
                for (no_match, _, _), abstain in zip(examples, decisions, strict=True)
            )
            detection_rate = detected / no_match_cases if no_match_cases else 0.0
            retention_rate = retained / answerable_cases if answerable_cases else 0.0
            points.append(
                GateCalibrationPoint(
                    min_signals=min_signals,
                    min_fused_score=min_score,
                    no_match_detection_rate=detection_rate,
                    answerable_retention_rate=retention_rate,
                    balanced_accuracy=(detection_rate + retention_rate) / 2,
                    no_match_cases=no_match_cases,
                    answerable_cases=answerable_cases,
                )
            )
    return GateCalibration(run_id=run_id, points=points, examples=len(examples))


def render_gate_calibration(run_id: int, *, runs_repo: EvaluationRunsRepo) -> str:
    """Render the experimental operating curve as Markdown."""

    calibration = calibrate_gate(run_id, runs_repo=runs_repo)
    lines = [
        f"# EXPERIMENTAL gate calibration — run {run_id}",
        "",
        "Thresholds below are a dev-split operating curve; they are never auto-applied.",
        "The display metric is balanced accuracy (mean of both rates).",
        "",
        "| min signals | min fused score | no_match detection | "
        "answerable retention | balanced accuracy |",
        "|---:|---:|---:|---:|---:|",
    ]
    for point in calibration.points:
        lines.append(
            f"| {point.min_signals} | {point.min_fused_score:.8f} | "
            f"{point.no_match_detection_rate:.3f} | "
            f"{point.answerable_retention_rate:.3f} | {point.balanced_accuracy:.3f} |"
        )
    lines.extend(
        [
            "",
            f"> EXPERIMENTAL: {EXPERIMENTAL_GATE_WARNING}",
            "",
        ]
    )
    return "\n".join(lines)
