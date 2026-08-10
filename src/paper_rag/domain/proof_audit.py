"""Fail-closed structured proof-audit contract (ADR-052)."""

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ProofAuditStatus(StrEnum):
    """Out-of-band audit outcome supplied by the trusted execution backend."""

    COMPLETE = "complete"
    INCOMPLETE = "incomplete"
    MALFORMED = "malformed"
    DUPLICATE = "duplicate"
    CONFLICTING = "conflicting"
    TRUNCATED = "truncated"


class ProofAuditEnvelope(BaseModel):
    """One schema-valid proof audit, attributable to one exact compiler attempt."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["proof-audit-v1"] = "proof-audit-v1"
    audit_attempt_id: str = Field(min_length=1)
    compiler_attempt_id: str = Field(min_length=1)
    target_declaration: str = Field(min_length=1)
    submitted_source_hash: str = Field(min_length=1)
    compiled_source_hash: str = Field(min_length=1)
    compiled_artifact_hash: str = Field(min_length=1)
    toolchain_id: str = Field(min_length=1)
    transitive_axioms: list[str]


class ProofAuditResult(BaseModel):
    """Audit channel independent of compiler stdout/stderr.

    ``envelopes`` intentionally accepts raw objects so a malformed trusted-backend response can
    be represented and rejected by the semantic gate instead of crashing or being normalized
    into an empty (apparently clean) axiom list.
    """

    model_config = ConfigDict(extra="forbid")

    status: ProofAuditStatus = ProofAuditStatus.INCOMPLETE
    envelopes: list[Any] = Field(default_factory=list)
    detail: str | None = None
