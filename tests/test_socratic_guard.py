from __future__ import annotations

import sqlite3

import pytest

from paper_rag.socratic import check_contract


def proof_unit(unit_id: str, proof_text: str, statement_text: str = "A theorem") -> sqlite3.Row:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    return connection.execute(
        "SELECT ? AS id, ? AS proof_text, ? AS statement_text",
        (unit_id, proof_text, statement_text),
    ).fetchone()


def test_n1_rejects_eight_token_verbatim_proof_overlap() -> None:
    proof = "first second third fourth fifth sixth seventh eighth ninth"
    report = check_contract(
        1,
        "Consider FIRST second third fourth fifth sixth seventh eighth before continuing.",
        retrieved_units=[proof_unit("pu-1", proof)],
        technique_vocab=[],
    )

    assert not report.passed
    assert [violation.check for violation in report.violations] == ["verbatim_proof_overlap"]
    assert "pu-1" in report.violations[0].detail


def test_overlap_threshold_is_twenty_at_n3_and_disabled_at_n4() -> None:
    words = [f"token{index}" for index in range(1, 22)]
    unit = proof_unit("pu-long", " ".join(words))
    nineteen = " ".join(words[:19])
    twenty = " ".join(words[:20])

    assert check_contract(
        3,
        nineteen,
        retrieved_units=[unit],
        technique_vocab=[],
    ).passed
    assert not check_contract(
        3,
        twenty,
        retrieved_units=[unit],
        technique_vocab=[],
    ).passed
    assert check_contract(
        4,
        " ".join(words),
        retrieved_units=[unit],
        technique_vocab=[],
    ).passed


def test_n1_rejects_retrieved_technique_name_after_normalization() -> None:
    report = check_contract(
        1,
        "Could a Universal Property help orient the objects?",
        retrieved_units=[],
        technique_vocab=["universal_property"],
    )

    assert not report.passed
    assert report.violations[0].check == "technique_name"
    assert check_contract(
        2,
        "Try the universal property.",
        retrieved_units=[],
        technique_vocab=["universal_property"],
    ).passed


@pytest.mark.parametrize(
    "hint",
    [
        "```math\nx = y + z\n```",
        "$$x = y + z$$",
        "1. Apply the lemma.\n2. Simplify the result.",
        "Step 1: Apply the lemma.",
    ],
)
def test_n1_rejects_fenced_or_enumerated_proof_steps(hint: str) -> None:
    report = check_contract(1, hint, retrieved_units=[], technique_vocab=[])
    assert not report.passed
    assert report.violations[0].check == "proof_step_structure"


def test_n3_allows_numbered_correspondence_mapping() -> None:
    report = check_contract(
        3,
        "1. object A ↔ object B",
        retrieved_units=[],
        technique_vocab=[],
    )

    assert report.passed
    assert report.violations == []


def test_n4_allows_step_formatted_solution() -> None:
    report = check_contract(
        4,
        "Step 1: apply the established correspondence.",
        retrieved_units=[],
        technique_vocab=[],
    )

    assert report.passed
    assert report.violations == []


@pytest.mark.parametrize("level", [1, 2, 3, 4])
def test_clean_hint_passes_each_level(level: int) -> None:
    hint = "Which structural property of the goal seems most relevant?"
    report = check_contract(  # type: ignore[arg-type]
        level,
        hint,
        retrieved_units=[proof_unit("pu-clean", "A wholly unrelated proof passage.")],
        technique_vocab=["compactness"],
    )
    assert report.passed
    assert report.violations == []


def test_multiple_n1_leaks_fail_closed_and_remain_auditable() -> None:
    proof = "take the kernel then apply exactness to obtain the desired factorization"
    report = check_contract(
        1,
        "Induction suggests this:\n1. take the kernel then apply exactness to obtain the desired",
        retrieved_units=[proof_unit("pu-many", proof)],
        technique_vocab=["induction"],
    )

    assert not report.passed
    assert {violation.check for violation in report.violations} == {
        "verbatim_proof_overlap",
        "technique_name",
        "proof_step_structure",
    }
    assert all(violation.detail for violation in report.violations)
