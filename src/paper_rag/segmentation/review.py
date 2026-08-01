"""Model-blind ProofUnit review export/import and persisted precision metrics."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from paper_rag.config import PARSER_VERSION, AppConfig, canonical_json, stable_hash
from paper_rag.core import ingest_pdf
from paper_rag.db import (
    CorrectionFields,
    EvaluationRunsRepo,
    ProofUnitsRepo,
    ReviewVerdict,
    SourceDocumentsRepo,
)
from paper_rag.errors import EvalError
from paper_rag.segmentation.models import ReviewReport, SegmentationReview
from paper_rag.segmentation.segmenter import proof_unit_id
from paper_rag.storage import write_private_text

REVIEW_PROMPT_VERSION = "seg-review-v1"


@dataclass(frozen=True)
class ReviewDeps:
    config: AppConfig
    proof_units: ProofUnitsRepo
    documents: SourceDocumentsRepo
    runs: EvaluationRunsRepo
    parser_version: str = PARSER_VERSION
    precision_threshold: float = 0.8
    repo_root: Path | None = None


def _git_commit(repo_root: Path | None) -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "uncommitted"


def export_review(out: Path, *, deps: ReviewDeps) -> int:
    rows = deps.proof_units.list_by_status("proposed")
    payloads: list[str] = []
    for row in rows:
        if row["parser_version"] != deps.parser_version:
            raise EvalError(
                f"proof unit {row['id']} uses parser {row['parser_version']}; "
                f"expected {deps.parser_version}"
            )
        payloads.append(
            canonical_json(
                {
                    "review_id": row["id"],
                    "paper_id": row["paper_id"],
                    "statement_kind": row["statement_kind"],
                    "statement_text": row["statement_text"],
                    "proof_text": row["proof_text"],
                    "statement_span": [
                        row["statement_char_start"],
                        row["statement_char_end"],
                    ],
                    "proof_span": [row["proof_char_start"], row["proof_char_end"]],
                    "verdict": None,
                    "reviewer": "",
                    "corrected_statement_span": None,
                    "corrected_proof_span": None,
                }
            )
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    write_private_text(
        out,
        "".join(f"{payload}\n" for payload in payloads),
        private_parent=False,
    )
    return len(payloads)


def _read_reviews(path: Path) -> list[SegmentationReview]:
    if not path.is_file():
        raise EvalError(f"segmentation review file not found: {path}")
    reviews: list[SegmentationReview] = []
    seen: set[str] = set()
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise EvalError(f"{path}:{line_number}: invalid JSON: {exc.msg}") from exc
        if not isinstance(raw, dict):
            raise EvalError(f"{path}:{line_number}: review must be an object")
        allowed = {
            "review_id",
            "verdict",
            "reviewer",
            "corrected_statement_span",
            "corrected_proof_span",
        }
        try:
            review = SegmentationReview.model_validate(
                {key: value for key, value in raw.items() if key in allowed}
            )
        except ValidationError as exc:
            raise EvalError(f"{path}:{line_number}: invalid review: {exc}") from exc
        if review.review_id in seen:
            raise EvalError(f"{path}:{line_number}: duplicate review_id '{review.review_id}'")
        seen.add(review.review_id)
        reviews.append(review)
    if not reviews:
        raise EvalError(f"segmentation review file contains no decisions: {path}")
    return reviews


def _paper_text(paper_id: str, deps: ReviewDeps) -> str:
    document = deps.documents.get_by_external_id(paper_id)
    if document is None:
        raise EvalError(f"paper not found for corrected review: {paper_id}")
    metadata = json.loads(document["metadata_json"] or "{}")
    source_path = metadata.get("source_path")
    if not isinstance(source_path, str) or not source_path:
        raise EvalError(f"paper {paper_id} has no source_path in metadata")
    paper = ingest_pdf(Path(source_path))
    if paper.content_hash != document["content_hash"]:
        raise EvalError(f"paper {paper_id} content changed since ingestion")
    return paper.text


def _validated_correction(
    review: SegmentationReview,
    paper_id: str,
    deps: ReviewDeps,
) -> CorrectionFields:
    statement_span = review.corrected_statement_span
    proof_span = review.corrected_proof_span
    if statement_span is None or proof_span is None:
        raise EvalError(f"review {review.review_id}: corrected spans are required")
    statement_start, statement_end = statement_span
    proof_start, proof_end = proof_span
    text = _paper_text(paper_id, deps)
    if (
        statement_start < 0
        or statement_end <= statement_start
        or proof_start < statement_end
        or proof_end <= proof_start
        or proof_end > len(text)
    ):
        raise EvalError(f"review {review.review_id}: corrected spans are invalid")
    start, end = statement_start, proof_end
    return {
        "new_unit_id": proof_unit_id(paper_id, start, end, deps.parser_version),
        "statement_text": text[statement_start:statement_end],
        "proof_text": text[proof_start:proof_end],
        "char_start": start,
        "char_end": end,
        "statement_char_start": statement_start,
        "statement_char_end": statement_end,
        "proof_char_start": proof_start,
        "proof_char_end": proof_end,
    }


def import_review(path: Path, *, deps: ReviewDeps) -> ReviewReport:
    if not 0 <= deps.precision_threshold <= 1:
        raise EvalError("segmentation precision threshold must be between 0 and 1")
    reviews = _read_reviews(path)
    rows: dict[str, sqlite3.Row] = {}
    for review in reviews:
        row = deps.proof_units.get(review.review_id)
        if row is None:
            raise EvalError(f"unknown proof unit in review: {review.review_id}")
        if row["status"] != "proposed":
            raise EvalError(f"proof unit {review.review_id} is already {row['status']}")
        if row["parser_version"] != deps.parser_version:
            raise EvalError(
                f"proof unit {review.review_id} parser version does not match review runtime"
            )
        rows[review.review_id] = row

    # Validate every correction before changing any unit status. A malformed later line
    # therefore cannot leave the earlier decisions partially applied. Collisions are
    # checked against both the stored units and the other corrections in this file:
    # two ``fix`` verdicts mapping to the same new unit id would otherwise raise a raw
    # IntegrityError from inside the apply loop.
    corrections: dict[str, CorrectionFields] = {}
    corrected_owners: dict[str, str] = {}
    for review in reviews:
        if review.verdict != "fix":
            continue
        correction = _validated_correction(
            review,
            str(rows[review.review_id]["paper_id"]),
            deps,
        )
        new_unit_id = correction["new_unit_id"]
        existing = deps.proof_units.get(new_unit_id)
        if existing is not None and new_unit_id != review.review_id:
            raise EvalError(
                f"review {review.review_id}: corrected boundaries for unit "
                f"{review.review_id} collide with existing unit {new_unit_id}"
            )
        owner = corrected_owners.get(new_unit_id)
        if owner is not None and owner != review.review_id:
            raise EvalError(
                f"reviews {owner} and {review.review_id}: corrected boundaries collide "
                f"on unit {new_unit_id}"
            )
        corrected_owners[new_unit_id] = review.review_id
        corrections[review.review_id] = correction

    reviewed_at = datetime.now(UTC).isoformat()
    validated = 0
    rejected = 0
    fixed = 0
    verdicts: list[ReviewVerdict] = []
    results: list[tuple[SegmentationReview, str]] = []
    for review in reviews:
        metadata: dict[str, object] = {
            "reviewer": review.reviewer,
            "reviewed_at": reviewed_at,
            "review_verdict": review.verdict,
        }
        final_id = review.review_id
        if review.verdict == "valid":
            verdicts.append(
                {
                    "unit_id": review.review_id,
                    "status": "validated",
                    "review_metadata": metadata,
                    "correction": None,
                }
            )
            validated += 1
        elif review.verdict == "invalid":
            verdicts.append(
                {
                    "unit_id": review.review_id,
                    "status": "rejected",
                    "review_metadata": metadata,
                    "correction": None,
                }
            )
            rejected += 1
        else:
            correction = corrections[review.review_id]
            final_id = correction["new_unit_id"]
            verdicts.append(
                {
                    "unit_id": review.review_id,
                    "status": "validated",
                    "review_metadata": metadata,
                    "correction": correction,
                }
            )
            validated += 1
            fixed += 1
        results.append((review, final_id))
    # One transaction: either every verdict lands or none does.
    deps.proof_units.apply_review_verdicts(verdicts)

    precision = validated / len(reviews)
    run_id = deps.runs.create(
        dataset_name="segmentation",
        dataset_version="v1",
        task_name="segmentation-validation",
        config_hash=deps.config.config_hash,
        prompt_version=REVIEW_PROMPT_VERSION,
        requested_models=[],
        fallback_disabled=True,
        split="dev",
        git_commit=_git_commit(deps.repo_root),
    )
    input_hashes: list[str] = []
    for review, final_id in results:
        digest = stable_hash(review.model_dump(mode="json"))
        input_hashes.append(digest)
        deps.runs.add_result(
            run_id=run_id,
            example_id=review.review_id,
            rank=None,
            candidate_id=final_id,
            candidate_source_id=None,
            score=1.0 if review.verdict in {"valid", "fix"} else 0.0,
            signal="segmentation_review",
            metadata={
                "verdict": review.verdict,
                "reviewer": review.reviewer,
                "reviewed_at": reviewed_at,
            },
        )
    metrics = {
        "reviewed": len(reviews),
        "validated": validated,
        "rejected": rejected,
        "fixed": fixed,
        "segmentation_precision": precision,
        "precision_threshold": deps.precision_threshold,
        "meets_threshold": precision >= deps.precision_threshold,
    }
    deps.runs.finish(
        run_id,
        status="ok" if precision >= deps.precision_threshold else "invalid",
        summary_metrics_json=canonical_json(metrics),
        input_hashes=sorted(input_hashes),
        usage={},
        estimated_cost_usd=0.0,
        latency_ms=0,
    )
    return ReviewReport(
        reviewed=len(reviews),
        validated=validated,
        rejected=rejected,
        fixed=fixed,
        precision=precision,
        threshold=deps.precision_threshold,
        evaluation_run_id=run_id,
    )
