"""Technique-card v1 models and per-unit batch reports."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class TechniqueCardPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    techniques: list[str] = Field(min_length=1)
    summary: str = Field(min_length=1)
    evidence_quotes: list[str] = Field(min_length=1)
    taxonomy_version: Literal["open-v0"] = "open-v0"


class TechniqueCard(TechniqueCardPayload):
    id: str
    proof_unit_id: str


class CardReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proof_unit_id: str
    status: Literal["succeeded", "skipped", "failed", "paused"]
    job_id: str | None = None
    card_id: str | None = None
    error: str | None = None


class BatchReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requested: int = Field(ge=0)
    succeeded: int = Field(default=0, ge=0)
    skipped: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    paused: int = Field(default=0, ge=0)
    status: Literal["ok", "partial", "paused"]
    reports: list[CardReport] = Field(default_factory=list)
