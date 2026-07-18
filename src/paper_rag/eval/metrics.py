"""Deterministic PR-0 retrieval metrics over persisted rows."""

from __future__ import annotations

import json
import sqlite3

from pydantic import BaseModel, ConfigDict

from paper_rag.eval.schemas import AnalogyEvaluation


class RetrievalMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    examples_processed: int
    failures: int
    positive_examples: int
    hit_at_5: float
    mrr: float
    no_match_cases: int
    correct_abstentions: int
    false_matches: int
    abstention_accuracy: float


def compute_retrieval_metrics(
    examples: list[AnalogyEvaluation],
    result_rows: list[sqlite3.Row],
) -> RetrievalMetrics:
    grouped: dict[str, list[sqlite3.Row]] = {}
    for row in result_rows:
        grouped.setdefault(str(row["evaluation_example_id"]), []).append(row)

    hits = 0
    reciprocal_ranks: list[float] = []
    correct_abstentions = 0
    false_matches = 0
    failures = 0
    processed = 0
    for example in examples:
        rows = grouped.get(example.id, [])
        if not rows:
            continue
        processed += 1
        metadata = [json.loads(row["metadata_json"]) for row in rows]
        if any(item.get("error") for item in metadata):
            failures += 1
            continue
        real_rows = [
            (row, item)
            for row, item in zip(rows, metadata, strict=True)
            if not item.get("abstained")
        ]
        if example.no_match:
            if real_rows:
                false_matches += 1
            else:
                correct_abstentions += 1
            continue
        matching_ranks = [
            int(row["rank"])
            for row, item in real_rows
            if item.get("positive_match") and row["rank"] is not None
        ]
        first_rank = min(matching_ranks) if matching_ranks else None
        hits += first_rank is not None and first_rank <= 5
        reciprocal_ranks.append(0.0 if first_rank is None else 1.0 / first_rank)

    positive_count = sum(not example.no_match for example in examples)
    no_match_count = sum(example.no_match for example in examples)
    return RetrievalMetrics(
        examples_processed=processed,
        failures=failures,
        positive_examples=positive_count,
        hit_at_5=hits / positive_count if positive_count else 0.0,
        mrr=sum(reciprocal_ranks) / positive_count if positive_count else 0.0,
        no_match_cases=no_match_count,
        correct_abstentions=correct_abstentions,
        false_matches=false_matches,
        abstention_accuracy=(correct_abstentions / no_match_count if no_match_count else 0.0),
    )
