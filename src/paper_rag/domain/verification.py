"""Verification invariant (spec §4.1): STATEMENT_ELABORATED != PROOF_VERIFIED.

PR-0 does not run Lean, but it defines the states, documents the valid transitions,
and provides the guard that any future verified artifact MUST pass. The guard is the
single semantic gate: there is no code path that reaches PROOF_VERIFIED without it.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from paper_rag.domain.proof_audit import (
    ProofAuditEnvelope,
    ProofAuditResult,
    ProofAuditStatus,
)
from paper_rag.errors import PaperRagError


class VerificationError(PaperRagError):
    """A verification-state transition or evidence check failed."""


class VerificationStatus(StrEnum):
    DRAFT = "DRAFT"
    INTERPRETATION_PROPOSED = "INTERPRETATION_PROPOSED"
    INTERPRETATION_CONFIRMED = "INTERPRETATION_CONFIRMED"
    STATEMENT_GENERATED = "STATEMENT_GENERATED"
    STATEMENT_ELABORATED = "STATEMENT_ELABORATED"
    PROOF_GENERATED = "PROOF_GENERATED"
    PROOF_COMPILED = "PROOF_COMPILED"
    PROOF_AUDITED = "PROOF_AUDITED"
    PROOF_VERIFIED = "PROOF_VERIFIED"
    FAILED = "FAILED"


_S = VerificationStatus

# The only valid forward path (plus FAILED from any non-terminal state).
ALLOWED_TRANSITIONS: dict[VerificationStatus, frozenset[VerificationStatus]] = {
    _S.DRAFT: frozenset({_S.INTERPRETATION_PROPOSED, _S.FAILED}),
    _S.INTERPRETATION_PROPOSED: frozenset({_S.INTERPRETATION_CONFIRMED, _S.FAILED}),
    _S.INTERPRETATION_CONFIRMED: frozenset({_S.STATEMENT_GENERATED, _S.FAILED}),
    _S.STATEMENT_GENERATED: frozenset({_S.STATEMENT_ELABORATED, _S.FAILED}),
    _S.STATEMENT_ELABORATED: frozenset({_S.PROOF_GENERATED, _S.FAILED}),
    _S.PROOF_GENERATED: frozenset({_S.PROOF_COMPILED, _S.FAILED}),
    _S.PROOF_COMPILED: frozenset({_S.PROOF_AUDITED, _S.FAILED}),
    _S.PROOF_AUDITED: frozenset({_S.PROOF_VERIFIED, _S.FAILED}),
    _S.PROOF_VERIFIED: frozenset(),
    _S.FAILED: frozenset(),
}


class VerificationEvidence(BaseModel):
    """Evidence a future Lean run must supply before an artifact can be verified."""

    model_config = ConfigDict(extra="forbid")

    compiler_exit_code: int
    target_declaration_exists: bool
    unsolved_goals: int = Field(ge=0)
    axiom_allowlist: list[str]
    compiled_source_hash: str
    submitted_source_hash: str
    target_declaration: str
    toolchain_id: str
    compiler_attempt_id: str | None
    audit_attempt_id: str | None
    compiled_artifact_hash: str | None
    proof_audit: ProofAuditResult


def can_transition(current: VerificationStatus, new: VerificationStatus) -> bool:
    return new in ALLOWED_TRANSITIONS[current]


def assert_transition(
    current: VerificationStatus,
    new: VerificationStatus,
    evidence: VerificationEvidence | None = None,
) -> None:
    """Guard for every state change. Reaching PROOF_VERIFIED additionally requires
    PROOF_AUDITED as the current state and clean evidence — so STATEMENT_ELABORATED
    (or anything else) can never be treated as PROOF_VERIFIED."""
    if not can_transition(current, new):
        raise VerificationError(
            f"invalid transition {current.value} -> {new.value}; "
            f"allowed: {sorted(s.value for s in ALLOWED_TRANSITIONS[current])}"
        )
    if new is VerificationStatus.PROOF_VERIFIED:
        if evidence is None:
            raise VerificationError("PROOF_VERIFIED requires verification evidence")
        assert_verification_evidence(evidence)


class StatementElaborationEvidence(BaseModel):
    """Evidence required before a session may be marked STATEMENT_ELABORATED (PR-4).

    This is deliberately a much weaker check than VerificationEvidence: it only asserts
    that the generated (sorry-bodied) *statement* type-checks standalone. It says nothing
    about unsolved goals being closed or axiom usage, because STATEMENT_ELABORATED != a
    proof having been verified (spec §4.1) — this evidence can never satisfy
    assert_verification_evidence, and no code path constructs a VerificationEvidence from it.
    """

    model_config = ConfigDict(extra="forbid")

    compiler_exit_code: int
    target_declaration_exists: bool
    timed_out: bool
    compiled_source_hash: str
    submitted_source_hash: str


def assert_statement_elaborated(evidence: StatementElaborationEvidence) -> None:
    """Guard for the STATEMENT_GENERATED -> STATEMENT_ELABORATED transition (PR-4)."""
    problems: list[str] = []
    if evidence.timed_out:
        problems.append("compilation timed out")
    if evidence.compiler_exit_code != 0:
        problems.append(f"compiler_exit_code == {evidence.compiler_exit_code}, expected 0")
    if not evidence.target_declaration_exists:
        problems.append("target declaration does not exist")
    if evidence.compiled_source_hash != evidence.submitted_source_hash:
        problems.append("compiled_source_hash != submitted_source_hash")
    if problems:
        raise VerificationError("cannot mark STATEMENT_ELABORATED: " + "; ".join(problems))


def assert_verification_evidence(evidence: VerificationEvidence) -> None:
    """spec §4.1: every condition must hold; failures are reported together."""
    problems: list[str] = []
    if evidence.compiler_exit_code != 0:
        problems.append(f"compiler_exit_code == {evidence.compiler_exit_code}, expected 0")
    if not evidence.target_declaration_exists:
        problems.append("target declaration does not exist")
    if evidence.unsolved_goals != 0:
        problems.append(f"unsolved_goals == {evidence.unsolved_goals}, expected 0")
    if evidence.compiled_source_hash != evidence.submitted_source_hash:
        problems.append("compiled_source_hash != submitted_source_hash")

    envelope: ProofAuditEnvelope | None = None
    if evidence.proof_audit.status is not ProofAuditStatus.COMPLETE:
        problems.append(
            f"proof audit status is {evidence.proof_audit.status.value}, expected complete"
        )
    if len(evidence.proof_audit.envelopes) != 1:
        problems.append(
            f"proof audit supplied {len(evidence.proof_audit.envelopes)} envelopes, "
            "expected exactly 1"
        )
    elif evidence.proof_audit.status is ProofAuditStatus.COMPLETE:
        try:
            envelope = ProofAuditEnvelope.model_validate(evidence.proof_audit.envelopes[0])
        except ValueError as exc:
            problems.append(f"proof audit envelope is malformed: {exc}")

    if envelope is not None:
        bindings = (
            ("compiler_attempt_id", envelope.compiler_attempt_id, evidence.compiler_attempt_id),
            ("audit_attempt_id", envelope.audit_attempt_id, evidence.audit_attempt_id),
            ("target_declaration", envelope.target_declaration, evidence.target_declaration),
            (
                "submitted_source_hash",
                envelope.submitted_source_hash,
                evidence.submitted_source_hash,
            ),
            ("compiled_source_hash", envelope.compiled_source_hash, evidence.compiled_source_hash),
            (
                "compiled_artifact_hash",
                envelope.compiled_artifact_hash,
                evidence.compiled_artifact_hash,
            ),
            ("toolchain_id", envelope.toolchain_id, evidence.toolchain_id),
        )
        for name, audited, expected in bindings:
            if expected is None or audited != expected:
                problems.append(f"proof audit {name} does not match compiler evidence")
        if "sorryAx" in envelope.transitive_axioms:
            problems.append("'sorryAx' present in transitive axioms (proof contains sorry)")
        non_allowlisted = [
            ax
            for ax in envelope.transitive_axioms
            if ax != "sorryAx" and ax not in evidence.axiom_allowlist
        ]
        if non_allowlisted:
            problems.append(f"non-allowlisted axioms: {non_allowlisted}")
    if problems:
        raise VerificationError("cannot mark PROOF_VERIFIED: " + "; ".join(problems))
