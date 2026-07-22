"""Candidate Lean statement generation (F2): statement only, never an attempted proof."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict

from paper_rag.errors import FormalizationError
from paper_rag.formalization.interpretation import NormalizedInterpretation

STATEMENT_PROMPT_VERSION = "statement_v1"

_DECLARATION_RE = re.compile(r"^\s*(?:theorem|lemma)\s+([A-Za-z_][A-Za-z0-9_'!]*)", re.MULTILINE)


def first_declaration_name(lean_source: str) -> str | None:
    """Return the first `theorem`/`lemma` name in the source, or None if there is none.

    Single source of truth for the declaration-name regex, reused by the sandbox to target
    `#print axioms` at the generated statement.
    """

    match = _DECLARATION_RE.search(lean_source)
    return match.group(1) if match else None


def extract_declaration_header(lean_source: str, decl_name: str) -> str | None:
    """Return the normalized header of ``theorem|lemma <decl_name>`` up to (not including) ``:=``.

    Locates the named declaration structurally and finds the matching ``:=`` at paren/bracket
    depth 0. Ignores earlier ``:=`` tokens in comments, preceding defs, or other decls so proof
    search cannot accept a mutated proposition via a poisoned prefix match.
    """

    pattern = re.compile(
        rf"(?m)^\s*((?:theorem|lemma)\s+{re.escape(decl_name)}\b)",
    )
    match = pattern.search(lean_source)
    if match is None:
        return None
    start = match.start(1)
    depth_paren = 0
    depth_bracket = 0
    depth_brace = 0
    i = match.end(1)
    n = len(lean_source)
    while i < n:
        ch = lean_source[i]
        nxt = lean_source[i + 1] if i + 1 < n else ""
        if ch == "-" and nxt == "-":
            nl = lean_source.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "/" and nxt == "-":
            end = lean_source.find("-/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch in "\"'«»:":
            # Skip string/char-like spans coarsely; Lean headers rarely need nested strings.
            if ch == '"':
                i += 1
                while i < n and lean_source[i] != '"':
                    if lean_source[i] == "\\":
                        i += 2
                        continue
                    i += 1
                i += 1
                continue
        if ch == "(":
            depth_paren += 1
        elif ch == ")":
            depth_paren = max(0, depth_paren - 1)
        elif ch == "[":
            depth_bracket += 1
        elif ch == "]":
            depth_bracket = max(0, depth_bracket - 1)
        elif ch == "{":
            depth_brace += 1
        elif ch == "}":
            depth_brace = max(0, depth_brace - 1)
        elif (
            ch == ":"
            and nxt == "="
            and depth_paren == 0
            and depth_bracket == 0
            and depth_brace == 0
        ):
            header = lean_source[start:i]
            return " ".join(header.split())
        i += 1
    return None


class GeneratedStatement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lean_source: str
    declaration_name: str


_SYSTEM_PROMPT = f"""You are generating a candidate Lean 4 statement (NOT a proof) for a
confirmed interpretation of a theorem.

Return ONLY a fenced ```lean code block containing exactly one `theorem` or `lemma`
declaration whose body is exactly `sorry` (or `by sorry`). Do not attempt to prove the
statement: any proof content beyond that placeholder is out of scope for this step and will
be rejected. Encode the hypotheses as explicit arguments/hypotheses of the declaration and
the conclusion as its return type.
Prompt version: {STATEMENT_PROMPT_VERSION}."""


def render_statement_prompt(interpretation: NormalizedInterpretation) -> tuple[str, str]:
    """Return `(system, user)` content for the statement-generation request."""

    hypotheses = "\n".join(f"- {item}" for item in interpretation.hypotheses) or "(none)"
    math_objects = ", ".join(interpretation.math_objects) or "(none)"
    user = (
        f"Informal statement:\n{interpretation.informal_statement}\n\n"
        f"Hypotheses:\n{hypotheses}\n\n"
        f"Conclusion:\n{interpretation.conclusion}\n\n"
        f"Mathematical objects involved: {math_objects}"
    )
    return _SYSTEM_PROMPT, user


def _extract_lean_block(raw_text: str) -> str:
    """Return the fenced block's contents, tolerating a missing closing fence.

    A truncated model response can open a ```` ```lean ```` fence without ever closing it;
    locating the close with ``str.find`` (not ``str.index``) avoids a stray ``ValueError``
    escaping to the caller. An unterminated fence falls back to the rest of the text, which
    then fails cleanly in ``parse_statement_response`` if it lacks a ``sorry`` body or a
    declaration.
    """

    for fence in ("```lean", "```"):
        marker = raw_text.find(fence)
        if marker == -1:
            continue
        start = marker + len(fence)
        end = raw_text.find("```", start)
        return raw_text[start:].strip() if end == -1 else raw_text[start:end].strip()
    return raw_text.strip()


def parse_statement_response(raw_text: str) -> GeneratedStatement:
    """Parse a model response into a GeneratedStatement, or raise FormalizationError.

    Rejects any response that does not contain a `sorry` placeholder body: statement
    generation produces a statement, never an attempted proof (spec §4.1 keeps
    STATEMENT_ELABORATED distinct from any PROOF_* state; a real proof body here would
    blur that line before elaboration even runs).
    """

    lean_source = _extract_lean_block(raw_text)
    if "sorry" not in lean_source:
        raise FormalizationError(
            "generated statement must contain a 'sorry' placeholder body; a proof attempt "
            "is out of scope for statement generation"
        )
    name = first_declaration_name(lean_source)
    if name is None:
        raise FormalizationError(
            "could not find a 'theorem'/'lemma' declaration in the generated Lean source"
        )
    return GeneratedStatement(lean_source=lean_source, declaration_name=name)
