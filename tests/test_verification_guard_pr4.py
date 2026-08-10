"""Frozen verification-guard regression (ADR-035, ADR-052 / spec §4.1).

PR-4 adds StatementElaborationEvidence/assert_statement_elaborated alongside the PR-0
verification guard, but must never weaken it. S05 deliberately strengthens that guard with the
ADR-052 structured-audit contract. Pinning the strengthened source and the unchanged transition
guard makes later edits fail loudly rather than silently accepting incomplete evidence.
"""

import hashlib
import inspect

from paper_rag.domain.verification import assert_transition, assert_verification_evidence

ASSERT_VERIFICATION_EVIDENCE_SHA256 = (
    "04fc68fdb3df68e522a642fd31693bab1c5bad2054bec498db4f41f47e73b993"
)
ASSERT_TRANSITION_SHA256 = "a6139b6e0e8cd4eac74ff2d8c9a98a8ed2345c6d41ca42dea382e4cff4d1f17d"


def _source_sha256(fn: object) -> str:
    return hashlib.sha256(inspect.getsource(fn).encode("utf-8")).hexdigest()  # type: ignore[arg-type]


def test_assert_verification_evidence_is_byte_identical_to_s05() -> None:
    assert _source_sha256(assert_verification_evidence) == ASSERT_VERIFICATION_EVIDENCE_SHA256


def test_assert_transition_is_byte_identical_to_pr0() -> None:
    assert _source_sha256(assert_transition) == ASSERT_TRANSITION_SHA256
