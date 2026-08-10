"""Lean compiler request/result types and transport protocol (ADR-030, ADR-033).

F1 defines only the shapes the rest of the engine depends on. The sandboxed subprocess
implementation (SubprocessLeanCompiler) is added in F3 — nothing in this module executes
untrusted source yet.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from paper_rag.domain.proof_audit import ProofAuditResult


class CompileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    lean_source: str
    toolchain_id: str
    timeout_s: int = Field(gt=0)
    memory_cap_gb: int = Field(gt=0)


class CompileResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exit_code: int
    timed_out: bool
    target_declaration_exists: bool
    unsolved_goals: int = Field(ge=0)
    transitive_axioms: list[str] = Field(default_factory=list)
    compiled_source_hash: str
    compiler_attempt_id: str | None = None
    audit_attempt_id: str | None = None
    compiled_artifact_hash: str | None = None
    proof_audit: ProofAuditResult = Field(default_factory=ProofAuditResult)
    stdout: str
    stderr: str
    duration_ms: int = Field(ge=0)


class LeanCompiler(Protocol):
    """One sandboxed compilation attempt. Never called with the raw request env.

    Implementations MUST NOT grant network access and MUST enforce request.timeout_s.
    """

    def compile(self, request: CompileRequest) -> CompileResult: ...
