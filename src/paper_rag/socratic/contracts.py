"""Executable N1–N4 disclosure contracts (ADR-025)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

type HintLevel = Literal[1, 2, 3, 4]
HINT_PROMPT_VERSION = "hint_v1"


class HintContract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    level: HintLevel
    may: list[str] = Field(min_length=1)
    must_not: list[str] = Field(min_length=1)


CONTRACTS: dict[HintLevel, HintContract] = {
    1: HintContract(
        level=1,
        may=[
            "restate the goal in the user's terms",
            "ask one guiding question",
            "name only the broad mathematical area",
        ],
        must_not=[
            "name a specific technique from the retrieved technique-card vocabulary",
            "cite or quote a retrieved statement or proof",
            "give any proof step",
        ],
    ),
    2: HintContract(
        level=2,
        may=[
            "name the expected technique or techniques",
            "identify an analogous source by title and statement reference",
        ],
        must_not=[
            "describe how the analogous proof executes",
            "quote retrieved proof text",
            "give any step of the user's proof",
        ],
    ),
    3: HintContract(
        level=3,
        may=[
            "explain how the analogous proof uses its technique",
            "map the analogous objects and steps onto the user's problem",
        ],
        must_not=[
            "perform a step of the user's proof",
        ],
    ),
    4: HintContract(
        level=4,
        may=[
            "give exactly one next concrete step of the user's proof",
        ],
        must_not=[
            "provide a complete proof",
        ],
    ),
}


def prompt_version_for(level: HintLevel) -> str:
    return f"{HINT_PROMPT_VERSION}_n{level}"


def render_contracts_for_review() -> str:
    """Render the generator's exact contracts for model-blind human review."""

    sections = ["Score contract_compliance from 0–2 against the exact disclosure contract below."]
    for level in (1, 2, 3, 4):
        contract = CONTRACTS[level]
        may = "\n".join(f"- MAY: {item}." for item in contract.may)
        must_not = "\n".join(f"- MUST NOT: {item}." for item in contract.must_not)
        sections.append(f"N{level}\n{may}\n{must_not}")
    return "\n\n".join(sections)
