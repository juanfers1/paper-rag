"""Deterministic, fail-closed checks for the disclosure contracts (ADR-026)."""

from __future__ import annotations

import re
import sqlite3

from pydantic import BaseModel, ConfigDict, model_validator

from paper_rag.socratic.contracts import HintLevel

_TOKEN = re.compile(r"\w+", re.UNICODE)
_FENCED_DERIVATION = re.compile(
    r"```|\$\$[\s\S]*?\$\$|\\\[[\s\S]*?\\\]|"
    r"\\begin\{(?:align\*?|equation\*?|proof)\}",
    re.IGNORECASE,
)
_ENUMERATED_STEP = re.compile(
    r"^\s*(?:step\s+\d+\s*[:.)]|\(?\d+\)\s*[:.]?|\d+[.)])\s+",
    re.IGNORECASE | re.MULTILINE,
)


class GuardViolation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    check: str
    level: HintLevel
    detail: str


class GuardReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    passed: bool
    violations: list[GuardViolation]

    @model_validator(mode="after")
    def _passed_matches_violations(self) -> GuardReport:
        if self.passed == bool(self.violations):
            raise ValueError("guard passes exactly when it has no violations")
        return self


def _tokens(value: str) -> list[str]:
    """Casefold and collapse text into Unicode word tokens."""

    return _TOKEN.findall(value.casefold())


def _contiguous_match(left: list[str], right: list[str], size: int) -> list[str] | None:
    if len(left) < size or len(right) < size:
        return None
    right_windows = {tuple(right[index : index + size]) for index in range(len(right) - size + 1)}
    for index in range(len(left) - size + 1):
        window = left[index : index + size]
        if tuple(window) in right_windows:
            return window
    return None


def _contains_phrase(haystack: list[str], needle: list[str]) -> bool:
    if not needle or len(needle) > len(haystack):
        return False
    return any(
        haystack[index : index + len(needle)] == needle
        for index in range(len(haystack) - len(needle) + 1)
    )


def check_contract(
    level: HintLevel,
    hint_text: str,
    *,
    retrieved_units: list[sqlite3.Row],
    technique_vocab: list[str],
) -> GuardReport:
    """Apply v0 leak heuristics before display.

    N1–N2 reject eight-token proof overlap; N3 rejects twenty-token overlap;
    N4 has no verbatim-overlap heuristic. N1 additionally rejects a retrieved
    technique phrase and structures that look like fenced derivations or
    enumerated proof steps. These checks intentionally prefer auditable false
    positives over silently disclosing content.
    """

    violations: list[GuardViolation] = []
    hint_tokens = _tokens(hint_text)
    overlap_threshold = {1: 8, 2: 8, 3: 20}.get(level)
    if overlap_threshold is not None:
        for unit in retrieved_units:
            match = _contiguous_match(
                hint_tokens,
                _tokens(str(unit["proof_text"])),
                overlap_threshold,
            )
            if match is not None:
                unit_id = str(unit["id"])
                violations.append(
                    GuardViolation(
                        check="verbatim_proof_overlap",
                        level=level,
                        detail=(
                            f"hint overlaps retrieved proof {unit_id} by at least "
                            f"{overlap_threshold} contiguous tokens"
                        ),
                    )
                )
                break

    if level == 1:
        for technique in technique_vocab:
            technique_tokens = _tokens(technique.replace("_", " ").replace("-", " "))
            if _contains_phrase(hint_tokens, technique_tokens):
                violations.append(
                    GuardViolation(
                        check="technique_name",
                        level=level,
                        detail=f"hint names retrieved technique: {technique}",
                    )
                )
                break

    # ADR-026 scopes proof-step shape heuristics to N1. Higher levels may
    # legitimately use numbered correspondences or step-formatted solutions.
    if level == 1:
        structures: list[str] = []
        if _FENCED_DERIVATION.search(hint_text):
            structures.append("fenced derivation or display-math block")
        if _ENUMERATED_STEP.search(hint_text):
            structures.append("enumerated proof-step structure")
        if structures:
            violations.append(
                GuardViolation(
                    check="proof_step_structure",
                    level=level,
                    detail=" and ".join(structures),
                )
            )

    return GuardReport(passed=not violations, violations=violations)
