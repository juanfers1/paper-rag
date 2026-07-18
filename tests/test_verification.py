import pytest

from paper_rag.domain.verification import (
    VerificationError,
    VerificationEvidence,
    VerificationStatus,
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
