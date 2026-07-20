"""Normalized interpretation contract (ADR-031): resolved once, then frozen for a session."""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, Field

from paper_rag.errors import FormalizationError

INTERPRETATION_PROMPT_VERSION = "interpretation_v1"


class NormalizedInterpretation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    informal_statement: str
    hypotheses: list[str] = Field(default_factory=list)
    conclusion: str
    math_objects: list[str] = Field(default_factory=list)


_SYSTEM_PROMPT = f"""You are normalizing a user's informal theorem statement into a precise,
structured interpretation before any formal (Lean) statement is generated.

Return ONLY a fenced ```json code block containing an object with exactly these keys:
- "informal_statement": a precise restatement of what is to be proved, in plain English
- "hypotheses": a list of every assumption the statement depends on (may be empty)
- "conclusion": the single claim being asserted, in plain English
- "math_objects": a list of the mathematical objects/structures involved (may be empty)

Do not invent hypotheses the user did not state or imply. Do not attempt to prove anything.
Prompt version: {INTERPRETATION_PROMPT_VERSION}."""


def render_interpretation_prompt(statement_text: str) -> tuple[str, str]:
    """Return `(system, user)` content for the interpretation-proposal request."""

    user = f"User theorem statement:\n{statement_text}"
    return _SYSTEM_PROMPT, user


def _extract_json_block(raw_text: str) -> str:
    """Return the fenced block's contents, tolerating a missing closing fence.

    A truncated model response can open a ```` ```json ```` fence without ever closing it;
    locating the close with ``str.find`` (not ``str.index``) avoids a stray ``ValueError``
    escaping to the caller. An unterminated fence falls back to the rest of the text, which
    then fails cleanly in ``parse_interpretation`` if it is not valid JSON.
    """

    for fence in ("```json", "```"):
        marker = raw_text.find(fence)
        if marker == -1:
            continue
        start = marker + len(fence)
        end = raw_text.find("```", start)
        return raw_text[start:].strip() if end == -1 else raw_text[start:end].strip()
    return raw_text.strip()


def parse_interpretation(raw_text: str) -> NormalizedInterpretation:
    """Parse a model response into a NormalizedInterpretation, or raise FormalizationError."""

    block = _extract_json_block(raw_text)
    try:
        payload = json.loads(block)
    except json.JSONDecodeError as exc:
        raise FormalizationError(f"interpretation response was not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise FormalizationError("interpretation response JSON must be an object")
    try:
        return NormalizedInterpretation.model_validate(payload)
    except Exception as exc:  # pydantic.ValidationError, kept generic to avoid a hard import
        raise FormalizationError(f"interpretation response failed validation: {exc}") from exc
