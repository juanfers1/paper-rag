"""Candidate Lean statement generation (F2): statement only, never an attempted proof."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict

from paper_rag.errors import FormalizationError
from paper_rag.formalization.interpretation import NormalizedInterpretation

STATEMENT_PROMPT_VERSION = "statement_v1"

_DECLARATION_RE = re.compile(r"^\s*(?:theorem|lemma)\s+([A-Za-z_][A-Za-z0-9_'!]*)", re.MULTILINE)


def _skip_trivia(source: str, i: int) -> int:
    """Skip whitespace and Lean comments, including nested block comments."""
    n = len(source)
    while i < n:
        if source[i].isspace():
            i += 1
            continue
        if source.startswith("--", i):
            newline = source.find("\n", i + 2)
            i = n if newline == -1 else newline + 1
            continue
        if source.startswith("/-", i):
            depth = 1
            i += 2
            while i < n and depth:
                if source.startswith("/-", i):
                    depth += 1
                    i += 2
                elif source.startswith("-/", i):
                    depth -= 1
                    i += 2
                else:
                    i += 1
            if depth:
                return n
            continue
        break
    return i


def _code_tokens(source: str) -> list[tuple[str, int, int]]:
    """Return identifier and ``:=`` tokens outside comments and quoted strings."""
    tokens: list[tuple[str, int, int]] = []
    i = 0
    n = len(source)
    while i < n:
        if source.startswith("--", i):
            newline = source.find("\n", i + 2)
            i = n if newline == -1 else newline + 1
        elif source.startswith("/-", i):
            depth = 1
            i += 2
            while i < n and depth:
                if source.startswith("/-", i):
                    depth += 1
                    i += 2
                elif source.startswith("-/", i):
                    depth -= 1
                    i += 2
                else:
                    i += 1
        elif source[i] == '"':
            i += 1
            while i < n:
                if source[i] == "\\":
                    i += 2
                elif source[i] == '"':
                    i += 1
                    break
                else:
                    i += 1
        elif source.startswith(":=", i):
            tokens.append((":=", i, i + 2))
            i += 2
        elif source[i].isalpha() or source[i] == "_":
            start = i
            i += 1
            while i < n and (source[i].isalnum() or source[i] in "_'!"):
                i += 1
            tokens.append((source[start:i], start, i))
        else:
            i += 1
    return tokens


def _optional_by_only(source: str) -> bool:
    """Whether source contains only trivia, or exactly ``by`` plus trivia."""
    i = _skip_trivia(source, 0)
    if i == len(source):
        return True
    if not source.startswith("by", i):
        return False
    end = i + 2
    if end < len(source) and (source[end].isalnum() or source[end] in "_'!"):
        return False
    return _skip_trivia(source, end) == len(source)


def locate_statement_placeholder(lean_source: str) -> tuple[str, str, str] | None:
    """Locate the sole statement placeholder without parsing a general Lean term.

    Statement generation is deliberately a tiny, fail-closed grammar: one real theorem or
    lemma followed by exactly one body placeholder (``:= sorry`` or ``:= by sorry``), with
    comments allowed around it.  In particular, a ``sorry`` in a proposition, a second
    declaration, or text hidden in nested comments cannot become the proof-search splice point.
    Returns ``(declaration_name, prefix_before_sorry, suffix_after_sorry)``.
    """
    first = _skip_trivia(lean_source, 0)
    tokens = _code_tokens(lean_source)
    if len(tokens) < 2 or tokens[0][1] != first or tokens[0][0] not in {"theorem", "lemma"}:
        return None
    declaration_name = tokens[1][0]
    if declaration_name == ":=":
        return None
    if sum(token[0] in {"theorem", "lemma"} for token in tokens) != 1:
        return None
    sorries = [token for token in tokens if token[0] == "sorry"]
    if len(sorries) != 1:
        return None
    _, sorry_start, sorry_end = sorries[0]
    if _skip_trivia(lean_source, sorry_end) != len(lean_source):
        return None
    assignments = [token for token in tokens if token[0] == ":=" and token[1] < sorry_start]
    if not assignments:
        return None
    assignment = assignments[-1]
    if not _optional_by_only(lean_source[assignment[2] : sorry_start]):
        return None
    return declaration_name, lean_source[:sorry_start], lean_source[sorry_end:]


def first_declaration_name(lean_source: str) -> str | None:
    """Return the first `theorem`/`lemma` name in the source, or None if there is none.

    Single source of truth for the declaration-name regex, reused by the sandbox to target
    `#print axioms` at the generated statement.
    """

    tokens = _code_tokens(lean_source)
    for index, token in enumerate(tokens[:-1]):
        if token[0] in {"theorem", "lemma"} and tokens[index + 1][0] != ":=":
            return tokens[index + 1][0]
    return None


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
    located = locate_statement_placeholder(lean_source)
    if located is None:
        raise FormalizationError(
            "generated statement must contain exactly one real theorem/lemma whose body is "
            "exactly `sorry` or `by sorry`"
        )
    name, _, _ = located
    return GeneratedStatement(lean_source=lean_source, declaration_name=name)
