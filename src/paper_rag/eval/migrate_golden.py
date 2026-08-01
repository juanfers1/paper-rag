"""Conservative analogies-v0 to proof-level analogies-v1 migration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from paper_rag.config import canonical_json
from paper_rag.db import ProofUnitsRepo
from paper_rag.errors import EvalError
from paper_rag.eval.importer import read_examples
from paper_rag.eval.schemas import (
    AnalogyExample,
    AnalogyExampleV1,
    RelevantProofSource,
)
from paper_rag.storage import write_private_text


class MigrationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mapped: int = Field(ge=0)
    needs_annotation: int = Field(ge=0)
    # ADR-023: counts no_match cases CARRIED into the v1 output (PR-1 counted them
    # as dropped; the field name is kept for interface stability).
    skipped_no_match_cases: int = Field(ge=0)


@dataclass(frozen=True)
class MigrationDeps:
    proof_units: ProofUnitsRepo


def migrate_golden_to_proof_ids(
    v0_path: Path,
    out_path: Path,
    *,
    deps: MigrationDeps,
) -> MigrationReport:
    examples = read_examples(v0_path)
    migrated: list[str] = []
    annotations: list[str] = []
    mapped = 0
    carried_no_match = 0
    for value in examples:
        if not isinstance(value, AnalogyExample):
            raise EvalError("golden migration accepts only analogies-v0 examples")
        if value.no_match:
            # ADR-023: v1 carries abstention cases (empty positives) so gate and
            # abstention metrics have no_match examples to be judged against.
            carried_no_match += 1
            migrated.append(
                canonical_json(
                    AnalogyExampleV1(
                        schema_version="v1",
                        id=value.id,
                        domain=value.domain,
                        target_statement=value.target_statement,
                        expected_techniques=value.expected_techniques,
                        relevant_sources=[],
                        hard_negatives=value.hard_negatives,
                        no_match=True,
                        pedagogical_rationale=value.pedagogical_rationale,
                        split=value.split,
                        metadata={**value.metadata, "migrated_from": "analogies-v0"},
                    ).model_dump(mode="json")
                )
            )
            continue
        proof_sources: list[RelevantProofSource] = []
        seen_proofs: set[str] = set()
        for source in value.relevant_sources:
            if source.span_hint is None:
                annotations.append(
                    canonical_json(
                        {
                            "example_id": value.id,
                            "paper_id": source.paper_id,
                            "span_hint": None,
                            "reason": "span_hint is missing",
                        }
                    )
                )
                continue
            hint = source.span_hint.casefold()
            matches = [
                row
                for row in deps.proof_units.list_for_paper(
                    source.paper_id,
                    status="validated",
                )
                if hint in f"{row['statement_text']}\n{row['proof_text']}".casefold()
            ]
            if not matches:
                annotations.append(
                    canonical_json(
                        {
                            "example_id": value.id,
                            "paper_id": source.paper_id,
                            "span_hint": source.span_hint,
                            "reason": "no validated ProofUnit contains the span_hint",
                        }
                    )
                )
                continue
            for unit in matches:
                proof_id = str(unit["id"])
                if proof_id in seen_proofs:
                    continue
                seen_proofs.add(proof_id)
                proof_sources.append(
                    RelevantProofSource(
                        proof_id=proof_id,
                        relevance=source.relevance,
                    )
                )
                mapped += 1
        if not proof_sources:
            continue
        migrated.append(
            canonical_json(
                AnalogyExampleV1(
                    schema_version="v1",
                    id=value.id,
                    domain=value.domain,
                    target_statement=value.target_statement,
                    expected_techniques=value.expected_techniques,
                    relevant_sources=proof_sources,
                    hard_negatives=value.hard_negatives,
                    no_match=False,
                    pedagogical_rationale=value.pedagogical_rationale,
                    split=value.split,
                    metadata={**value.metadata, "migrated_from": "analogies-v0"},
                ).model_dump(mode="json")
            )
        )

    write_private_text(
        out_path,
        "".join(f"{line}\n" for line in migrated),
        private_parent=False,
    )
    annotation_path = out_path.with_name("needs-annotation.jsonl")
    write_private_text(
        annotation_path,
        "".join(f"{line}\n" for line in annotations),
        private_parent=False,
    )
    return MigrationReport(
        mapped=mapped,
        needs_annotation=len(annotations),
        skipped_no_match_cases=carried_no_match,
    )
