"""Markdown evaluation reports from canonical SQLite state."""

from __future__ import annotations

import json

from paper_rag.db import EvaluationRunsRepo
from paper_rag.errors import EvalError
from paper_rag.retrieval import EXPERIMENTAL_GATE_WARNING


def render_report(eval_run_id: int, *, runs_repo: EvaluationRunsRepo) -> str:
    run = runs_repo.get(eval_run_id)
    if run is None:
        raise EvalError(f"evaluation run not found: {eval_run_id}")
    metrics = json.loads(run["summary_metrics_json"] or "{}")
    requested = json.loads(run["requested_models_json"] or "[]")
    effective = json.loads(run["effective_models_json"] or "[]")
    usage = json.loads(run["usage_json"] or "{}")
    result_rows = runs_repo.results(eval_run_id)
    is_socratic = run["task_name"] == "socratic-hints"
    rate_models = metrics.get("guard_violation_rates", {})
    model_order = list(
        dict.fromkeys(
            [
                *(str(value) for value in requested),
                *(str(value) for value in effective),
                *(str(value) for value in usage),
                *(str(value) for value in rate_models if isinstance(rate_models, dict)),
            ]
        )
    )
    model_labels = {model: f"model-{index}" for index, model in enumerate(model_order, start=1)}
    displayed_requested = (
        [model_labels[str(model)] for model in requested] if is_socratic else requested
    )
    displayed_effective = (
        [model_labels[str(model)] for model in effective] if is_socratic else effective
    )
    warnings: list[str] = []
    if run["git_commit"] in {"unknown", "uncommitted"}:
        warnings.append("Git commit was unavailable; source reproducibility is reduced.")
    model_mismatches = int(metrics.get("model_mismatches", 0))
    if model_mismatches:
        warnings.append("Requested and effective model sets differ; the run is invalid.")
    if not bool(run["fallback_disabled"]):
        warnings.append("Fallback was not disabled; this violates the evaluation invariant.")
    persisted_examples = len({row["evaluation_example_id"] for row in result_rows})
    is_fusion = run["task_name"] == "retrieval-fusion"
    if is_fusion:
        warnings.append(f"EXPERIMENTAL gate: {EXPERIMENTAL_GATE_WARNING}")
        if metrics.get("gate_observe_mode"):
            warnings.append(
                "The experimental gate ran in observe mode; zero abstentions are not "
                "a calibrated result."
            )

    lines = [
        (
            f"# EXPERIMENTAL fusion evaluation report — run {eval_run_id}"
            if is_fusion
            else f"# Evaluation report — run {eval_run_id}"
        ),
        "",
        f"- Dataset: `{run['dataset_name']}-{run['dataset_version']}`",
        f"- Split: `{run['split']}`",
        f"- Task: `{run['task_name']}`",
        f"- Status: `{run['status']}`",
        f"- Git commit: `{run['git_commit']}`",
        f"- Config hash: `{run['config_hash']}`",
        f"- Prompt version: `{run['prompt_version']}`",
        f"- Examples/results persisted: `{persisted_examples}` / `{len(result_rows)}`",
        f"- Fallback disabled: `{bool(run['fallback_disabled'])}`",
        f"- Requested models: `{displayed_requested}`",
        f"- Effective models: `{displayed_effective}`",
        f"- Estimated cost (USD): `{run['estimated_cost_usd']}`",
        f"- Latency (ms): `{run['latency_ms']}`",
        "",
        "## Metrics",
        "",
    ]
    displayed_metrics = {
        key: value for key, value in metrics.items() if key != "guard_violation_rates"
    }
    if displayed_metrics:
        lines.extend(f"- {key}: `{value}`" for key, value in sorted(displayed_metrics.items()))
    else:
        lines.append("- No summary metrics were recorded.")
    if is_socratic:
        rates = metrics.get("guard_violation_rates", {})
        lines.extend(
            [
                "",
                "## Guard violation rates",
                "",
                "| Model | Level | Violations | Checked | Rate |",
                "|---|---:|---:|---:|---:|",
            ]
        )
        rendered = False
        if isinstance(rates, dict):
            for model, by_level in sorted(rates.items()):
                if not isinstance(by_level, dict):
                    continue
                for level, values in sorted(by_level.items()):
                    if not isinstance(values, dict):
                        continue
                    rendered = True
                    lines.append(
                        f"| {model_labels[str(model)]} | {level} | "
                        f"{values.get('violations', 0)} | "
                        f"{values.get('checked', 0)} | {float(values.get('rate', 0.0)):.1%} |"
                    )
        if not rendered:
            lines.append("| (none) | — | 0 | 0 | 0.0% |")
    lines.extend(["", "## Usage by model", ""])
    if usage:
        lines.extend(
            f"- `{model_labels[str(model)] if is_socratic else model}`: `{values}`"
            for model, values in sorted(usage.items())
        )
    else:
        lines.append("- No model calls (retrieval-only run).")
    lines.extend(["", "## Reproducibility warnings", ""])
    lines.extend(f"- {warning}" for warning in warnings)
    if not warnings:
        lines.append("- None.")
    return "\n".join(lines) + "\n"
