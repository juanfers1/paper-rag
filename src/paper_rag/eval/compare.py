"""Side-by-side persisted retrieval-run comparisons (ADR-022)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from paper_rag.db import EvaluationRunsRepo
from paper_rag.errors import EvalError
from paper_rag.retrieval import EXPERIMENTAL_GATE_WARNING


def _display(value: object) -> str:
    if isinstance(value, float):
        return f"{value:.4f}"
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    if value is None:
        return "—"
    return str(value).replace("|", "\\|")


def _parser_version(
    run_id: int,
    metrics: dict[str, Any],
    *,
    runs_repo: EvaluationRunsRepo,
) -> str:
    summary_value = metrics.get("parser_version")
    if isinstance(summary_value, str) and summary_value:
        return summary_value
    versions: set[str] = set()
    for row in runs_repo.results(run_id):
        metadata = json.loads(row["metadata_json"] or "{}")
        value = metadata.get("parser_version")
        if isinstance(value, str) and value:
            versions.add(value)
    return ", ".join(sorted(versions)) if versions else "unknown"


def _row(label: str, values: list[object]) -> str:
    return f"| {label} | " + " | ".join(_display(value) for value in values) + " |"


def render_comparison(run_ids: list[int], *, runs_repo: EvaluationRunsRepo) -> str:
    """Compare runs of one dataset and split, refusing misleading cross-dataset tables."""

    if len(run_ids) < 2:
        raise EvalError("eval compare requires at least two run ids")
    if len(set(run_ids)) != len(run_ids):
        raise EvalError("eval compare run ids must be unique")
    runs: list[sqlite3.Row] = []
    for run_id in run_ids:
        run = runs_repo.get(run_id)
        if run is None:
            raise EvalError(f"evaluation run not found: {run_id}")
        if run["status"] == "running":
            raise EvalError(f"eval compare requires completed runs; run {run_id} is still running")
        runs.append(run)
    dataset_keys = {(str(run["dataset_name"]), str(run["dataset_version"])) for run in runs}
    if len(dataset_keys) != 1:
        raise EvalError("eval compare refuses runs from different datasets")
    splits = {str(run["split"]) for run in runs}
    if len(splits) != 1:
        raise EvalError("eval compare refuses runs from different dataset splits")

    metrics = [json.loads(run["summary_metrics_json"] or "{}") for run in runs]
    dataset_name, dataset_version = next(iter(dataset_keys))
    split = next(iter(splits))
    headers = [f"run {run_id}" for run_id in run_ids]
    lines = [
        f"# Retrieval comparison — {dataset_name}-{dataset_version} ({split})",
        "",
        "| Metric | " + " | ".join(headers) + " |",
        "|---|" + "---:|" * len(headers),
        _row("Task", [run["task_name"] for run in runs]),
        _row("Status", [run["status"] for run in runs]),
        _row("Hit@5", [item.get("hit_at_5") for item in metrics]),
        _row("MRR", [item.get("mrr") for item in metrics]),
        _row(
            "Correct abstentions",
            [item.get("correct_abstentions") for item in metrics],
        ),
        _row("False matches on no_match", [item.get("false_matches") for item in metrics]),
        _row(
            "Per-signal contribution",
            [item.get("per_signal_contribution") for item in metrics],
        ),
        _row("Latency (ms)", [run["latency_ms"] for run in runs]),
        _row("Gate settings", [item.get("gate_config") for item in metrics]),
        _row(
            "Gate mode",
            [
                "observe" if item.get("gate_observe_mode") else "configured/disabled"
                for item in metrics
            ],
        ),
        _row("Config hash", [run["config_hash"] for run in runs]),
        _row("Git commit", [run["git_commit"] for run in runs]),
        _row("Prompt version", [run["prompt_version"] for run in runs]),
        _row(
            "Parser version",
            [
                _parser_version(run_id, item, runs_repo=runs_repo)
                for run_id, item in zip(run_ids, metrics, strict=True)
            ],
        ),
    ]
    if any(run["task_name"] == "retrieval-fusion" for run in runs):
        lines.extend(
            [
                "",
                f"> EXPERIMENTAL gate: {EXPERIMENTAL_GATE_WARNING}",
            ]
        )
    return "\n".join(lines) + "\n"
