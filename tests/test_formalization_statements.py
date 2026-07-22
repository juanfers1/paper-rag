import pytest

from paper_rag.errors import FormalizationError
from paper_rag.formalization.interpretation import NormalizedInterpretation
from paper_rag.formalization.statements import (
    STATEMENT_PROMPT_VERSION,
    GeneratedStatement,
    parse_statement_response,
    render_statement_prompt,
)


def test_render_statement_prompt_includes_interpretation_fields() -> None:
    interpretation = NormalizedInterpretation(
        informal_statement="Every finite subgroup of F* is cyclic.",
        hypotheses=["G is a finite subgroup of F*"],
        conclusion="G is cyclic",
        math_objects=["field", "subgroup"],
    )
    system, user = render_statement_prompt(interpretation)
    assert STATEMENT_PROMPT_VERSION in system
    assert "sorry" in system
    assert "G is a finite subgroup of F*" in user
    assert "G is cyclic" in user
    assert "field, subgroup" in user


def test_parse_statement_response_extracts_lean_block_and_declaration_name() -> None:
    raw = """Here is the candidate statement:
```lean
theorem finite_subgroup_cyclic (G : Type*) [Group G] [Fintype G] : True := by sorry
```
"""
    parsed = parse_statement_response(raw)
    assert isinstance(parsed, GeneratedStatement)
    assert parsed.declaration_name == "finite_subgroup_cyclic"
    assert "sorry" in parsed.lean_source


def test_parse_statement_response_accepts_lemma_declaration() -> None:
    raw = "```lean\nlemma my_lemma : True := sorry\n```"
    parsed = parse_statement_response(raw)
    assert parsed.declaration_name == "my_lemma"


def test_parse_statement_response_rejects_missing_sorry() -> None:
    raw = "```lean\ntheorem t : True := trivial\n```"
    with pytest.raises(FormalizationError, match="sorry"):
        parse_statement_response(raw)


def test_parse_statement_response_rejects_missing_declaration() -> None:
    raw = "```lean\n-- just a comment\nsorry\n```"
    with pytest.raises(FormalizationError, match="theorem.*lemma"):
        parse_statement_response(raw)


@pytest.mark.parametrize(
    "source",
    [
        "theorem t : let p : Prop := sorry; p := by sorry",
        "theorem t : True := sorry\ntheorem hidden : True := by sorry",
        "/- theorem decoy : True := by sorry -/\ntheorem t : True := by trivial",
    ],
)
def test_parse_statement_response_rejects_non_body_or_ambiguous_sorry(source: str) -> None:
    with pytest.raises(FormalizationError, match="exactly one real theorem/lemma"):
        parse_statement_response(source)


def test_parse_statement_response_accepts_unfenced_source() -> None:
    parsed = parse_statement_response("theorem t : True := by sorry")
    assert parsed.declaration_name == "t"


def test_parse_statement_response_recovers_from_unterminated_fence() -> None:
    # A truncated response opens ```lean but never closes it; the declaration must still be
    # recovered rather than raising a stray ValueError from a missing closing fence.
    parsed = parse_statement_response("```lean\ntheorem t : True := by sorry")
    assert parsed.declaration_name == "t"
    assert "sorry" in parsed.lean_source


def test_parse_statement_response_unterminated_fence_missing_sorry_raises_formalization_error() -> (
    None
):
    # An unterminated fence whose body is a proof attempt must fail as a FormalizationError
    # (so the engine marks the session FAILED), never as an uncaught ValueError.
    with pytest.raises(FormalizationError, match="sorry"):
        parse_statement_response("```lean\ntheorem t : True := trivial")
