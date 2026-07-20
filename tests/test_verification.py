import pytest

from paper_rag.domain.verification import (
    StatementElaborationEvidence,
    VerificationError,
    VerificationEvidence,
    VerificationStatus,
    assert_statement_elaborated,
    assert_transition,
)


def evidence(**changes) -> VerificationEvidence:  # type: ignore[no-untyped-def]
    values = {
        "compiler_exit_code": 0,
        "target_declaration_exists": True,
        "unsolved_goals": 0,
        "transitive_axioms": ["propext"],
        "axiom_allowlist": ["propext"],
        "compiled_source_hash": "same",
        "submitted_source_hash": "same",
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
