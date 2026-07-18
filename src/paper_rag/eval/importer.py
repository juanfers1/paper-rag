"""Validate a complete JSONL dataset before making idempotent database writes."""

from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from paper_rag.config import canonical_json, stable_hash
from paper_rag.db import EvaluationExamplesRepo, ProofUnitsRepo, SourceDocumentsRepo
from paper_rag.errors import EvalError
from paper_rag.eval.schemas import (
    AnalogyExample,
    AnalogyExampleV1,
    EvaluationExample,
    parse_example,
)

_DATASET_ID = re.compile(r"^(.+)-(v\d+)$")


class ImportReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_name: str
    dataset_version: str
    total: int
    inserted: int
    unchanged: int


def dataset_parts(dataset_id: str) -> tuple[str, str]:
    match = _DATASET_ID.fullmatch(dataset_id)
    if not match:
        raise EvalError(f"dataset id '{dataset_id}' must end in a version such as '-v0'")
    return match.group(1), match.group(2)


def read_examples(path: Path) -> list[EvaluationExample]:
    if not path.is_file():
        raise EvalError(f"dataset file not found: {path}")
    parsed: list[EvaluationExample] = []
    seen: set[str] = set()
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise EvalError(f"{path}:{line_number}: invalid JSON: {exc.msg}") from exc
        if not isinstance(raw, dict):
            raise EvalError(f"{path}:{line_number}: each JSONL line must be an object")
        try:
            example = parse_example(raw)
        except ValidationError as exc:
            raise EvalError(f"{path}:{line_number}: invalid example: {exc}") from exc
        if example.id in seen:
            raise EvalError(f"{path}:{line_number}: duplicate id '{example.id}'")
        seen.add(example.id)
        parsed.append(example)
    if not parsed:
        raise EvalError(f"dataset file contains no examples: {path}")
    return parsed


def import_dataset(
    path: Path,
    dataset_id: str,
    *,
    examples_repo: EvaluationExamplesRepo,
    documents_repo: SourceDocumentsRepo | None = None,
    proof_units_repo: ProofUnitsRepo | None = None,
) -> ImportReport:
    dataset_name, dataset_version = dataset_parts(dataset_id)
    examples = read_examples(path)

    known_papers = documents_repo.known_external_ids() if documents_repo else set()
    if known_papers:
        for example in examples:
            if not isinstance(example, AnalogyExample):
                continue
            missing = sorted(
                source.paper_id
                for source in example.relevant_sources
                if source.paper_id not in known_papers
            )
            if missing:
                raise EvalError(
                    f"example '{example.id}' references unknown positive papers: {missing}"
                )

    if proof_units_repo is not None:
        for example in examples:
            if not isinstance(example, AnalogyExampleV1):
                continue
            invalid: list[str] = []
            for source in example.relevant_sources:
                unit = proof_units_repo.get(source.proof_id)
                if unit is None or unit["status"] != "validated":
                    invalid.append(source.proof_id)
            if invalid:
                raise EvalError(
                    f"example '{example.id}' references missing or unvalidated ProofUnits: "
                    f"{sorted(invalid)}"
                )

    serialized: list[tuple[EvaluationExample, str, str]] = []
    for example in examples:
        value = example.model_dump(mode="json")
        payload = canonical_json(value)
        digest = stable_hash(value)
        existing = examples_repo.get(dataset_name, dataset_version, example.id)
        if existing is not None and existing["content_hash"] != digest:
            raise EvalError(
                f"example '{example.id}' conflicts with an existing row in "
                f"{dataset_name}-{dataset_version}"
            )
        serialized.append((example, payload, digest))

    inserted = 0
    unchanged = 0
    for example, payload, digest in serialized:
        outcome = examples_repo.upsert_idempotent(
            example_id=example.id,
            dataset_name=dataset_name,
            dataset_version=dataset_version,
            split=example.split,
            example_type=example.example_type,
            payload_json=payload,
            content_hash=digest,
        )
        inserted += outcome == "inserted"
        unchanged += outcome == "unchanged"
    return ImportReport(
        dataset_name=dataset_name,
        dataset_version=dataset_version,
        total=len(examples),
        inserted=inserted,
        unchanged=unchanged,
    )
