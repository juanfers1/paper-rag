"""Blind export and validated score import for human review."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from paper_rag.config import canonical_json
from paper_rag.db import EvaluationRunsRepo
from paper_rag.errors import EvalError
from paper_rag.eval.schemas import BlindReviewScore
from paper_rag.socratic.contracts import render_contracts_for_review
from paper_rag.storage import write_private_text


def export_blind(
    run_id: int,
    output: Path,
    *,
    runs_repo: EvaluationRunsRepo,
) -> int:
    run = runs_repo.get(run_id)
    if run is None:
        raise EvalError(f"evaluation run not found: {run_id}")
    rows = []
    for result in runs_repo.results(run_id):
        if result["signal"] != "model_output":
            continue
        metadata = json.loads(result["metadata_json"])
        if metadata.get("status") not in {"ok", "invalid"}:
            continue
        row = {
            "review_id": f"{run_id}:{result['id']}",
            "example_id": result["evaluation_example_id"],
            "output": metadata.get("output", ""),
            "context_ids": metadata.get("context_ids", []),
            "rubric": {
                "correctness": None,
                "spoiler": None,
                "usefulness": None,
                "analogy_fidelity": None,
                "analogy_appropriateness": None,
                "contract_compliance": None,
                "reviewer_notes": "",
            },
        }
        if "hint_level" in metadata:
            row.update(
                {
                    "hint_level": metadata["hint_level"],
                    "guard_report": metadata.get("guard_report"),
                    "contract_instructions": render_contracts_for_review(),
                }
            )
        rows.append(row)
    output.parent.mkdir(parents=True, exist_ok=True)
    write_private_text(
        output,
        "".join(canonical_json(row) + "\n" for row in rows),
        private_parent=False,
    )
    return len(rows)


def import_scores(
    run_id: int,
    path: Path,
    *,
    runs_repo: EvaluationRunsRepo,
) -> int:
    if runs_repo.get(run_id) is None:
        raise EvalError(f"evaluation run not found: {run_id}")
    if not path.is_file():
        raise EvalError(f"score file not found: {path}")
    scores: list[tuple[BlindReviewScore, int]] = []
    seen: set[str] = set()
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            score = BlindReviewScore.model_validate_json(line)
        except ValidationError as exc:
            raise EvalError(f"{path}:{line_number}: invalid score: {exc}") from exc
        if score.review_id in seen:
            raise EvalError(f"{path}:{line_number}: duplicate review_id '{score.review_id}'")
        seen.add(score.review_id)
        prefix, separator, result_text = score.review_id.partition(":")
        if separator != ":" or prefix != str(run_id) or not result_text.isdigit():
            raise EvalError(
                f"{path}:{line_number}: review_id '{score.review_id}' "
                f"does not belong to run {run_id}"
            )
        result_id = int(result_text)
        result = runs_repo.get_result(result_id)
        if result is None or int(result["evaluation_run_id"]) != run_id:
            raise EvalError(f"{path}:{line_number}: unknown review_id '{score.review_id}'")
        scores.append((score, result_id))

    for score, result_id in scores:
        result = runs_repo.get_result(result_id)
        if result is None:  # guarded during the validation pass above
            raise EvalError(f"evaluation result disappeared during score import: {result_id}")
        metadata = json.loads(result["metadata_json"])
        metadata["human_scores"] = score.model_dump(exclude={"review_id"})
        runs_repo.update_result_metadata(result_id, metadata)
    return len(scores)
