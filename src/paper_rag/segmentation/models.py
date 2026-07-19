"""Strict PR-1 models for ProofUnits and resumable segmentation reports."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ProofUnitStatus = Literal["proposed", "validated", "rejected"]
StatementKind = Literal["theorem", "lemma", "proposition", "corollary", "other"]


class ProofUnit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    paper_id: str
    statement_text: str
    proof_text: str
    char_start: int = Field(ge=0)
    char_end: int = Field(gt=0)
    parser_version: str
    status: ProofUnitStatus
    job_id: str


class SegmentationProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement_span: tuple[int, int]
    proof_span: tuple[int, int]
    statement_kind: StatementKind

    @model_validator(mode="after")
    def _ordered_nonempty_spans(self) -> SegmentationProposal:
        statement_start, statement_end = self.statement_span
        proof_start, proof_end = self.proof_span
        if statement_start < 0 or statement_end <= statement_start:
            raise ValueError("statement_span must be a non-empty, non-negative range")
        if proof_start < 0 or proof_end <= proof_start:
            raise ValueError("proof_span must be a non-empty, non-negative range")
        if statement_end > proof_start:
            raise ValueError("statement_span must end before proof_span begins")
        return self


class SegmentReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paper_id: str
    status: Literal["succeeded", "skipped", "failed", "paused"]
    job_id: str | None = None
    proposed: int = Field(default=0, ge=0)
    proof_unit_ids: list[str] = Field(default_factory=list)
    error: str | None = None


class BatchReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requested: int = Field(ge=0)
    succeeded: int = Field(default=0, ge=0)
    skipped: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    paused: int = Field(default=0, ge=0)
    status: Literal["ok", "partial", "paused"]
    reports: list[SegmentReport] = Field(default_factory=list)


class SegmentationReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_id: str = Field(min_length=1)
    verdict: Literal["valid", "invalid", "fix"]
    reviewer: str = Field(min_length=1)
    corrected_statement_span: tuple[int, int] | None = None
    corrected_proof_span: tuple[int, int] | None = None

    @model_validator(mode="after")
    def _fix_requires_corrected_spans(self) -> SegmentationReview:
        if self.verdict == "fix" and (
            self.corrected_statement_span is None or self.corrected_proof_span is None
        ):
            raise ValueError("verdict 'fix' requires both corrected spans")
        if self.verdict != "fix" and (
            self.corrected_statement_span is not None or self.corrected_proof_span is not None
        ):
            raise ValueError("corrected spans are allowed only with verdict 'fix'")
        return self


class ReviewReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewed: int = Field(ge=0)
    validated: int = Field(ge=0)
    rejected: int = Field(ge=0)
    fixed: int = Field(ge=0)
    precision: float = Field(ge=0, le=1)
    threshold: float = Field(ge=0, le=1)
    evaluation_run_id: int
