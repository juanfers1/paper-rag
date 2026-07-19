from __future__ import annotations

from pathlib import Path

import pytest

from paper_rag.config import GateConfig
from paper_rag.db import Database, EvaluationRunsRepo
from paper_rag.errors import EvalError
from paper_rag.retrieval import (
    Candidate,
    calibrate_gate,
    evaluate_gate,
    render_gate_calibration,
)


def candidate(score: float, signals: int) -> Candidate:
    return Candidate(
        candidate_id="candidate-1",
        paper_id="paper-1",
        per_signal_rank={f"signal-{index}": 1 for index in range(signals)},
        fused_score=score,
    )


def test_experimental_gate_applies_score_and_signal_thresholds() -> None:
    cfg = GateConfig(min_fused_score=0.03, min_signals=2, enabled=True)
    assert evaluate_gate([], cfg).model_dump() == {
        "abstain": True,
        "reason": "no_candidates",
        "top_score": 0.0,
        "supporting_signals": 0,
    }
    assert evaluate_gate([candidate(0.02, 1)], cfg).reason == ("below_score_and_signal_thresholds")
    assert evaluate_gate([candidate(0.04, 1)], cfg).reason == "insufficient_supporting_signals"
    assert evaluate_gate([candidate(0.02, 2)], cfg).reason == "below_fused_score_threshold"
    accepted = evaluate_gate([candidate(0.04, 2)], cfg)
    assert not accepted.abstain and accepted.reason == "accepted"


def test_disabled_experimental_gate_observes_without_abstaining() -> None:
    decision = evaluate_gate(
        [],
        GateConfig(min_fused_score=1.0, min_signals=3, enabled=False),
    )
    assert not decision.abstain
    assert decision.reason == "experimental_gate_disabled"


def fusion_run(tmp_path: Path, *, split: str = "dev") -> tuple[EvaluationRunsRepo, int]:
    database = Database(tmp_path / "gate.sqlite3")
    database.migrate()
    runs = EvaluationRunsRepo(database.connect())
    run_id = runs.create(
        dataset_name="analogies",
        dataset_version="v1",
        task_name="retrieval-fusion",
        config_hash="config-hash",
        prompt_version="retrieval-fusion-v0",
        requested_models=[],
        split=split,
        git_commit="abc123",
    )
    examples = [
        ("no-match-low", True, 0.01, {"lexical": 1}),
        ("no-match-mid", True, 0.02, {"lexical": 1}),
        ("answerable-mid", False, 0.8, {"lexical": 1, "statement": 1}),
        (
            "answerable-high",
            False,
            0.9,
            {"lexical": 1, "statement": 1, "technique": 1},
        ),
    ]
    for example_id, no_match, score, ranks in examples:
        runs.add_result(
            run_id=run_id,
            example_id=example_id,
            rank=1,
            candidate_id=f"candidate:{example_id}",
            candidate_source_id="paper-1",
            score=score,
            signal="rrf",
            metadata={"no_match": no_match, "per_signal_rank": ranks},
        )
    runs.finish(
        run_id,
        status="ok",
        summary_metrics_json="{}",
        estimated_cost_usd=0.0,
    )
    return runs, run_id


def test_calibration_sweeps_deciles_and_finds_known_separation(tmp_path: Path) -> None:
    runs, run_id = fusion_run(tmp_path)
    report = calibrate_gate(run_id, runs_repo=runs)
    assert report.examples == 4
    perfect = [
        point
        for point in report.points
        if point.min_signals == 1 and point.min_fused_score == pytest.approx(0.8)
    ]
    assert len(perfect) == 1
    assert perfect[0].no_match_detection_rate == 1.0
    assert perfect[0].answerable_retention_rate == 1.0
    assert perfect[0].balanced_accuracy == 1.0

    markdown = render_gate_calibration(run_id, runs_repo=runs)
    assert "EXPERIMENTAL gate calibration" in markdown
    assert "never auto-applied" in markdown
    assert "No presentar la abstención como métrica calibrada definitiva" in markdown


def test_calibration_refuses_non_dev_and_non_fusion_runs(tmp_path: Path) -> None:
    runs, run_id = fusion_run(tmp_path, split="test")
    with pytest.raises(EvalError, match="dev-split"):
        calibrate_gate(run_id, runs_repo=runs)

    baseline = runs.create(
        dataset_name="analogies",
        dataset_version="v1",
        task_name="retrieval-baseline",
        config_hash="config-hash",
        prompt_version="retrieval-v0",
        requested_models=[],
        split="dev",
    )
    with pytest.raises(EvalError, match="not a retrieval-fusion"):
        calibrate_gate(baseline, runs_repo=runs)

    running = runs.create(
        dataset_name="analogies",
        dataset_version="v1",
        task_name="retrieval-fusion",
        config_hash="other-config",
        prompt_version="retrieval-fusion-v0",
        requested_models=[],
        split="dev",
    )
    with pytest.raises(EvalError, match="completed run"):
        calibrate_gate(running, runs_repo=runs)
