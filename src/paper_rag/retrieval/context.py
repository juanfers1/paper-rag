"""Bounded serialization for retrieved text treated as untrusted data (ADR-044)."""

from __future__ import annotations

import json
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict

UNTRUSTED_CONTEXT_START = "<UNTRUSTED_RETRIEVED_CONTEXT>"
UNTRUSTED_CONTEXT_END = "</UNTRUSTED_RETRIEVED_CONTEXT>"


class ContextExcerpt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str
    paper_id: str
    title: str
    authors: tuple[str, ...] = ()
    text: str


def token_upper_bound(value: str) -> int:
    """Conservative tokenizer-independent bound for byte-level model tokenizers."""

    return len(value.encode("utf-8"))


def _json_line(excerpt: ContextExcerpt) -> str:
    # Escaping angle brackets prevents retrieved text from forging our boundary markers.
    return (
        json.dumps(excerpt.model_dump(mode="json"), ensure_ascii=True, sort_keys=True)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )


def serialize_untrusted_context(
    excerpts: Iterable[ContextExcerpt], *, max_bytes: int, max_tokens: int
) -> tuple[str, tuple[ContextExcerpt, ...]]:
    """Serialize complete authorized excerpts without exceeding either configured ceiling."""

    if max_bytes <= 0 or max_tokens <= 0:
        raise ValueError("context ceilings must be positive")
    selected: list[ContextExcerpt] = []
    lines: list[str] = []
    for excerpt in excerpts:
        candidate_lines = [*lines, _json_line(excerpt)]
        candidate = (
            UNTRUSTED_CONTEXT_START
            + "\n"
            + "\n".join(candidate_lines)
            + "\n"
            + UNTRUSTED_CONTEXT_END
        )
        if len(candidate.encode("utf-8")) > max_bytes or token_upper_bound(candidate) > max_tokens:
            continue
        selected.append(excerpt)
        lines = candidate_lines
    if not lines:
        return "", ()
    return (
        UNTRUSTED_CONTEXT_START + "\n" + "\n".join(lines) + "\n" + UNTRUSTED_CONTEXT_END,
        tuple(selected),
    )
