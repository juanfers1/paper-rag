import pytest

from paper_rag.domain.proof_audit import ProofAuditResult, ProofAuditStatus
from paper_rag.domain.verification import (
    StatementElaborationEvidence,
    VerificationError,
    VerificationEvidence,
    VerificationStatus,
    assert_statement_elaborated,
    assert_transition,
)


def evidence(**changes) -> VerificationEvidence:  # type: ignore[no-untyped-def]
    axioms = changes.pop("transitive_axioms", ["propext"])
    envelope = {
        "schema_version": "proof-audit-v1",
        "audit_attempt_id": "audit-1",
        "compiler_attempt_id": "compile-1",
        "target_declaration": "wanted",
        "submitted_source_hash": "same",
        "compiled_source_hash": "same",
        "compiled_artifact_hash": "artifact",
        "toolchain_id": "lean#manifest",
        "transitive_axioms": axioms,
    }
    values = {
        "compiler_exit_code": 0,
        "target_declaration_exists": True,
        "unsolved_goals": 0,
        "axiom_allowlist": ["propext"],
        "compiled_source_hash": "same",
        "submitted_source_hash": "same",
        "target_declaration": "wanted",
        "toolchain_id": "lean#manifest",
        "compiler_attempt_id": "compile-1",
        "audit_attempt_id": "audit-1",
        "compiled_artifact_hash": "artifact",
        "proof_audit": ProofAuditResult(status=ProofAuditStatus.COMPLETE, envelopes=[envelope]),
    }
    values.update(changes)
    return VerificationEvidence(**values)


def test_statement_elaborated_is_not_proof_verified() -> None:
    with pytest.raises(VerificationError, match="invalid transition"):
        assert_transition(
            VerificationStatus.STATEMENT_ELABORATED,
            VerificationStatus.PROOF_VERIFIED,
            evidence(),
        )


@pytest.mark.parametrize(
    "bad_evidence",
    [
        evidence(transitive_axioms=["sorryAx"]),
        evidence(transitive_axioms=["choice"], axiom_allowlist=[]),
        evidence(compiled_source_hash="compiled", submitted_source_hash="submitted"),
        evidence(unsolved_goals=1),
    ],
)
def test_unclean_evidence_blocks_verification(bad_evidence: VerificationEvidence) -> None:
    with pytest.raises(VerificationError, match="cannot mark PROOF_VERIFIED"):
        assert_transition(
            VerificationStatus.PROOF_AUDITED,
            VerificationStatus.PROOF_VERIFIED,
            bad_evidence,
        )


def test_audited_clean_proof_can_be_verified() -> None:
    assert_transition(
        VerificationStatus.PROOF_AUDITED,
        VerificationStatus.PROOF_VERIFIED,
        evidence(),
    )


@pytest.mark.parametrize(
    ("audit", "message"),
    [
        (ProofAuditResult(), "status is incomplete"),
        (
            ProofAuditResult(status=ProofAuditStatus.COMPLETE, envelopes=[]),
            "expected exactly 1",
        ),
        (
            ProofAuditResult(status=ProofAuditStatus.DUPLICATE, envelopes=[{}, {}]),
            "status is duplicate",
        ),
        (
            ProofAuditResult(status=ProofAuditStatus.CONFLICTING, envelopes=[{}, {}]),
            "status is conflicting",
        ),
        (
            ProofAuditResult(
                status=ProofAuditStatus.COMPLETE,
                envelopes=[{"schema_version": "proof-audit-v1", "transitive_axioms": "[]"}],
            ),
            "malformed",
        ),
        (
            ProofAuditResult(status=ProofAuditStatus.TRUNCATED),
            "status is truncated",
        ),
    ],
)
@pytest.mark.security_regression
def test_missing_duplicate_malformed_conflicting_or_truncated_audit_fails_closed(
    audit: ProofAuditResult, message: str
) -> None:
    with pytest.raises(VerificationError, match=message):
        assert_transition(
            VerificationStatus.PROOF_AUDITED,
            VerificationStatus.PROOF_VERIFIED,
            evidence(proof_audit=audit),
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("target_declaration", "other"),
        ("compiler_attempt_id", "compile-other"),
        ("audit_attempt_id", "audit-other"),
        ("submitted_source_hash", "other-source"),
        ("compiled_source_hash", "other-source"),
        ("compiled_artifact_hash", "other-artifact"),
        ("toolchain_id", "other-toolchain"),
    ],
)
@pytest.mark.security_regression
def test_audit_envelope_must_bind_every_compiler_fact(field: str, value: str) -> None:
    clean = evidence()
    envelope = dict(clean.proof_audit.envelopes[0])
    envelope[field] = value
    audit = ProofAuditResult(status=ProofAuditStatus.COMPLETE, envelopes=[envelope])
    with pytest.raises(VerificationError, match=field):
        assert_transition(
            VerificationStatus.PROOF_AUDITED,
            VerificationStatus.PROOF_VERIFIED,
            clean.model_copy(update={"proof_audit": audit}),
        )


def elaboration_evidence(**changes) -> StatementElaborationEvidence:  # type: ignore[no-untyped-def]
    values = {
        "compiler_exit_code": 0,
        "target_declaration_exists": True,
        "timed_out": False,
        "compiled_source_hash": "same",
        "submitted_source_hash": "same",
    }
    values.update(changes)
    return StatementElaborationEvidence(**values)


def test_clean_elaboration_evidence_passes() -> None:
    assert_statement_elaborated(elaboration_evidence())


@pytest.mark.parametrize(
    "bad_evidence",
    [
        elaboration_evidence(timed_out=True),
        elaboration_evidence(compiler_exit_code=1),
        elaboration_evidence(target_declaration_exists=False),
        elaboration_evidence(compiled_source_hash="a", submitted_source_hash="b"),
    ],
)
def test_unclean_elaboration_evidence_blocks_elaboration(
    bad_evidence: StatementElaborationEvidence,
) -> None:
    with pytest.raises(VerificationError, match="cannot mark STATEMENT_ELABORATED"):
        assert_statement_elaborated(bad_evidence)


def test_statement_elaboration_evidence_can_never_satisfy_proof_verified() -> None:
    """StatementElaborationEvidence has no unsolved_goals/axiom fields at all, so passing
    it where VerificationEvidence is required (spec §4.1) fails hard rather than silently
    satisfying the PROOF_VERIFIED guard."""
    with pytest.raises(AttributeError):
        assert_transition(
            VerificationStatus.PROOF_AUDITED,
            VerificationStatus.PROOF_VERIFIED,
            elaboration_evidence(),  # type: ignore[arg-type]
        )
