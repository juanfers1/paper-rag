"""PR-4 frozen-guard regression (ADR-035 / spec §4.1).

PR-4 adds StatementElaborationEvidence/assert_statement_elaborated alongside the PR-0
verification guard, but must never weaken it. Pinning the exact source of
assert_verification_evidence and assert_transition makes any accidental edit to the PR-0
guard fail loudly here, rather than silently letting STATEMENT_ELABORATED evidence satisfy
PROOF_VERIFIED.
"""

import hashlib
import inspect

from paper_rag.domain.verification import assert_transition, assert_verification_evidence

ASSERT_VERIFICATION_EVIDENCE_SHA256 = (
    "86e60f0e849b2536b19ac98f453743eaeff81241498f0e86d2baa36cac42d728"
)
ASSERT_TRANSITION_SHA256 = "a6139b6e0e8cd4eac74ff2d8c9a98a8ed2345c6d41ca42dea382e4cff4d1f17d"


def _source_sha256(fn: object) -> str:
    return hashlib.sha256(inspect.getsource(fn).encode("utf-8")).hexdigest()  # type: ignore[arg-type]


def test_assert_verification_evidence_is_byte_identical_to_pr0() -> None:
    assert _source_sha256(assert_verification_evidence) == ASSERT_VERIFICATION_EVIDENCE_SHA256


def test_assert_transition_is_byte_identical_to_pr0() -> None:
    assert _source_sha256(assert_transition) == ASSERT_TRANSITION_SHA256
