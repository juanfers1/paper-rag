"""Fail-closed structured proof-audit contract (ADR-052)."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

_SHA256_PATTERN = r"^[0-9a-f]{64}$"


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

    model_config = ConfigDict(extra="forbid", revalidate_instances="always")

    schema_version: Literal["proof-audit-v1"] = "proof-audit-v1"
    audit_attempt_id: str = Field(min_length=1)
    compiler_attempt_id: str = Field(min_length=1)
    target_declaration: str = Field(min_length=1)
    submitted_source_hash: str = Field(pattern=_SHA256_PATTERN)
    compiled_source_hash: str = Field(pattern=_SHA256_PATTERN)
    compiled_artifact_hash: str = Field(pattern=_SHA256_PATTERN)
    toolchain_id: str = Field(min_length=1)
    transitive_axioms: list[str]


class ProofAuditResult(BaseModel):
    """Audit channel independent of compiler stdout/stderr.

    ``envelopes`` accepts only JSON-safe values. A malformed trusted-backend response is carried
    as a JSON value and rejected by the semantic gate; non-JSON Python objects are rejected before
    they can crash hashing or persistence.
    """

    model_config = ConfigDict(extra="forbid")

    status: ProofAuditStatus = ProofAuditStatus.INCOMPLETE
    envelopes: list[JsonValue] = Field(default_factory=list)
    detail: str | None = None
