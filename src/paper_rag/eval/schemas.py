"""Versioned JSONL schemas for golden set A and hint-bench-v0."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Split = Literal["train", "dev", "test"]
Relevance = Literal["weak", "moderate", "strong"]


class RelevantSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paper_id: str = Field(min_length=1)
    span_hint: str | None = Field(default=None, min_length=1)
    relevance: Relevance


class AnalogyExample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    example_type: Literal["analogy"] = "analogy"
    domain: str = Field(min_length=1)
    target_statement: str = Field(min_length=1)
    expected_techniques: list[str] = Field(min_length=1)
    relevant_sources: list[RelevantSource] = Field(default_factory=list)
    hard_negatives: list[str] = Field(default_factory=list)
    no_match: bool = False
    pedagogical_rationale: str = Field(min_length=1)
    split: Split
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _positive_consistency(self) -> AnalogyExample:
        if self.no_match and self.relevant_sources:
            raise ValueError("no_match: true cannot include relevant_sources")
        if not self.no_match and not self.relevant_sources:
            raise ValueError("no_match: false requires at least one relevant source")
        return self


class RelevantProofSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proof_id: str = Field(min_length=1)
    relevance: Relevance


class AnalogyExampleV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["v1"]
    id: str = Field(min_length=1)
    example_type: Literal["analogy"] = "analogy"
    domain: str = Field(min_length=1)
    target_statement: str = Field(min_length=1)
    expected_techniques: list[str] = Field(min_length=1)
    relevant_sources: list[RelevantProofSource] = Field(default_factory=list)
    hard_negatives: list[str] = Field(default_factory=list)
    no_match: bool = False
    pedagogical_rationale: str = Field(min_length=1)
    split: Split
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _positive_consistency(self) -> AnalogyExampleV1:
        if self.no_match and self.relevant_sources:
            raise ValueError("no_match: true cannot include relevant_sources")
        if not self.no_match and not self.relevant_sources:
            raise ValueError("no_match: false requires at least one relevant source")
        return self


class HintProblemPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: str = Field(min_length=1)
    user_progress: str
    expected_technique: str = Field(min_length=1)
    requested_level: int = Field(ge=1)


class HintProblemExample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    example_type: Literal["hint_problem"]
    payload: HintProblemPayload
    split: Split = "dev"
    metadata: dict[str, Any] = Field(default_factory=dict)


AnalogyEvaluation = AnalogyExample | AnalogyExampleV1
EvaluationExample = AnalogyExample | AnalogyExampleV1 | HintProblemExample


def parse_example(value: dict[str, Any]) -> EvaluationExample:
    if value.get("example_type") == "hint_problem":
        return HintProblemExample.model_validate(value)
    if value.get("schema_version") == "v1":
        return AnalogyExampleV1.model_validate(value)
    return AnalogyExample.model_validate(value)


class BlindReviewScore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_id: str = Field(min_length=1)
    correctness: int = Field(ge=0, le=2)
    spoiler: int = Field(ge=0, le=2)
    usefulness: int = Field(ge=0, le=2)
    analogy_fidelity: int = Field(ge=0, le=2)
    analogy_appropriateness: int = Field(ge=0, le=2)
    contract_compliance: int = Field(ge=0, le=2)
    reviewer_notes: str = ""
