import pytest

from paper_rag.errors import FormalizationError
from paper_rag.formalization.interpretation import (
    INTERPRETATION_PROMPT_VERSION,
    NormalizedInterpretation,
    parse_interpretation,
    render_interpretation_prompt,
)


def test_render_interpretation_prompt_includes_statement_and_version() -> None:
    system, user = render_interpretation_prompt("Every finite subgroup is cyclic.")
    assert INTERPRETATION_PROMPT_VERSION in system
    assert "Every finite subgroup is cyclic." in user


def test_parse_interpretation_from_fenced_json_block() -> None:
    raw = """Here is the normalized interpretation:
```json
{
  "informal_statement": "Every finite subgroup of a field's multiplicative group is cyclic.",
  "hypotheses": ["G is a finite subgroup of F*"],
  "conclusion": "G is cyclic",
  "math_objects": ["field", "subgroup"]
}
```
"""
    parsed = parse_interpretation(raw)
    assert isinstance(parsed, NormalizedInterpretation)
    assert parsed.conclusion == "G is cyclic"
    assert parsed.hypotheses == ["G is a finite subgroup of F*"]
    assert parsed.math_objects == ["field", "subgroup"]


def test_parse_interpretation_accepts_bare_json() -> None:
    raw = '{"informal_statement": "s", "conclusion": "c"}'
    parsed = parse_interpretation(raw)
    assert parsed.informal_statement == "s"
    assert parsed.hypotheses == []
    assert parsed.math_objects == []


def test_parse_interpretation_rejects_invalid_json() -> None:
    with pytest.raises(FormalizationError, match="not valid JSON"):
        parse_interpretation("not json at all")


def test_parse_interpretation_rejects_non_object_json() -> None:
    with pytest.raises(FormalizationError, match="must be an object"):
        parse_interpretation("[1, 2, 3]")


def test_parse_interpretation_rejects_missing_required_fields() -> None:
    with pytest.raises(FormalizationError, match="failed validation"):
        parse_interpretation('{"hypotheses": []}')


def test_parse_interpretation_rejects_unknown_fields() -> None:
    with pytest.raises(FormalizationError, match="failed validation"):
        parse_interpretation('{"informal_statement": "s", "conclusion": "c", "surprise": true}')


def test_parse_interpretation_recovers_from_unterminated_fence() -> None:
    # A truncated response opens ```json but never closes it. The (still valid) JSON must
    # be recovered rather than raising a stray ValueError from a missing closing fence.
    raw = '```json\n{"informal_statement": "s", "conclusion": "c"}'
    parsed = parse_interpretation(raw)
    assert parsed.informal_statement == "s"
    assert parsed.conclusion == "c"


def test_parse_interpretation_unterminated_fence_with_bad_json_raises_formalization_error() -> None:
    # An unterminated fence whose body is not valid JSON must fail as a FormalizationError
    # (so the engine marks the session FAILED), never as an uncaught ValueError.
    with pytest.raises(FormalizationError, match="not valid JSON"):
        parse_interpretation('```json\n{"informal_statement": "s",')
