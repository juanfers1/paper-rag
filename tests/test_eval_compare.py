from __future__ import annotations

import json
from pathlib import Path

import pytest

from paper_rag.db import Database, EvaluationRunsRepo
from paper_rag.errors import EvalError
from paper_rag.eval import render_comparison


def make_run(
    runs: EvaluationRunsRepo,
    *,
    task: str,
    dataset_name: str = "analogies",
    dataset_version: str = "v1",
    split: str = "dev",
) -> int:
    run_id = runs.create(
        dataset_name=dataset_name,
        dataset_version=dataset_version,
        task_name=task,
        config_hash=f"config-{task}",
        prompt_version=f"prompt-{task}",
        requested_models=[],
        split=split,
        git_commit=f"commit-{task}",
    )
    summary: dict[str, object] = {
        "hit_at_5": 1.0 if task == "retrieval-fusion" else 0.5,
        "mrr": 0.75,
        "correct_abstentions": 2,
        "false_matches": 1,
    }
    if task == "retrieval-fusion":
        summary.update(
            {
                "per_signal_contribution": {"lexical": 0.5, "statement": 1.0},
                "gate_config": {
                    "enabled": True,
                    "min_fused_score": 0.0,
                    "min_signals": 1,
                },
                "gate_observe_mode": True,
                "parser_version": "parser-v1",
            }
        )
    runs.add_result(
        run_id=run_id,
        example_id="example-1",
        rank=1,
        candidate_id="candidate-1",
        candidate_source_id="paper-1",
        score=0.5,
        signal="rrf" if task == "retrieval-fusion" else "baseline_v1",
        metadata={"parser_version": "parser-v1", "positive_match": True},
    )
    runs.finish(
        run_id,
        status="ok",
        summary_metrics_json=json.dumps(summary, sort_keys=True),
        estimated_cost_usd=0.0,
        latency_ms=12,
    )
    return run_id


def test_render_comparison_has_metrics_provenance_and_gate_snapshot(tmp_path: Path) -> None:
    database = Database(tmp_path / "compare.sqlite3")
    database.migrate()
    runs = EvaluationRunsRepo(database.connect())
    baseline = make_run(runs, task="retrieval-baseline")
    fusion = make_run(runs, task="retrieval-fusion")

    markdown = render_comparison([baseline, fusion], runs_repo=runs)
    assert "Retrieval comparison — analogies-v1 (dev)" in markdown
    for label in (
        "Hit@5",
        "MRR",
        "Correct abstentions",
        "False matches on no_match",
        "Per-signal contribution",
        "Latency (ms)",
        "Config hash",
        "Git commit",
        "Prompt version",
        "Parser version",
        "Gate settings",
    ):
        assert label in markdown
    assert '"min_signals":1' in markdown
    assert "EXPERIMENTAL gate" in markdown


def test_render_comparison_refuses_cross_dataset_and_split(tmp_path: Path) -> None:
    database = Database(tmp_path / "compare-errors.sqlite3")
    database.migrate()
    runs = EvaluationRunsRepo(database.connect())
    first = make_run(runs, task="retrieval-baseline")
    other_dataset = make_run(
        runs,
        task="retrieval-fusion",
        dataset_name="other",
    )
    with pytest.raises(EvalError, match="different datasets"):
        render_comparison([first, other_dataset], runs_repo=runs)

    other_split = make_run(runs, task="retrieval-fusion", split="test")
    with pytest.raises(EvalError, match="different dataset splits"):
        render_comparison([first, other_split], runs_repo=runs)


def test_render_comparison_requires_two_existing_unique_runs(tmp_path: Path) -> None:
    database = Database(tmp_path / "compare-inputs.sqlite3")
    database.migrate()
    runs = EvaluationRunsRepo(database.connect())
    run_id = make_run(runs, task="retrieval-baseline")
    with pytest.raises(EvalError, match="at least two"):
        render_comparison([run_id], runs_repo=runs)
    with pytest.raises(EvalError, match="unique"):
        render_comparison([run_id, run_id], runs_repo=runs)
    with pytest.raises(EvalError, match="not found"):
        render_comparison([run_id, 999], runs_repo=runs)

    running = runs.create(
        dataset_name="analogies",
        dataset_version="v1",
        task_name="retrieval-fusion",
        config_hash="running-config",
        prompt_version="running-prompt",
        requested_models=[],
        split="dev",
    )
    with pytest.raises(EvalError, match="completed runs"):
        render_comparison([run_id, running], runs_repo=runs)
