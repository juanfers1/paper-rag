"""Normalize heterogeneous retrieval carriers into fusion candidates (ADR-020)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from paper_rag.db.repos import ProofUnitsRepo
from paper_rag.retrieval.signals import SignalHit


class Candidate(BaseModel):
    """One proof-level candidate, or a chunk when no validated proof overlaps it."""

    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    paper_id: str
    per_signal_rank: dict[str, int] = Field(default_factory=dict)
    fused_score: float = Field(default=0.0, ge=0.0)


def _validated_direct_proof(
    hit: SignalHit,
    proof_units: ProofUnitsRepo,
) -> tuple[str, str] | None:
    if hit.proof_id is None:
        return None
    unit = proof_units.get(hit.proof_id)
    if (
        unit is None
        or unit["status"] != "validated"
        or unit["paper_id"] != hit.paper_id
        or unit["parser_version"] != hit.parser_version
    ):
        return None
    return str(unit["id"]), str(unit["paper_id"])


def _overlapping_proof(
    hit: SignalHit,
    proof_units: ProofUnitsRepo,
) -> tuple[str, str] | None:
    if hit.chunk_id is None:
        return None
    hit_end = hit.start_index + len(hit.text)
    overlaps: list[tuple[int, str, str]] = []
    for unit in proof_units.list_for_paper(hit.paper_id, status="validated"):
        if unit["parser_version"] != hit.parser_version:
            continue
        overlap = min(hit_end, int(unit["char_end"])) - max(
            hit.start_index,
            int(unit["char_start"]),
        )
        if overlap > 0:
            overlaps.append((overlap, str(unit["id"]), str(unit["paper_id"])))
    if not overlaps:
        return None
    # One carrier normalizes to one candidate. Prefer the strongest overlap;
    # stable unit-id ordering makes equal overlaps deterministic.
    _, unit_id, paper_id = min(overlaps, key=lambda item: (-item[0], item[1]))
    return unit_id, paper_id


def _candidate_key(
    hit: SignalHit,
    proof_units: ProofUnitsRepo,
) -> tuple[str, str] | None:
    direct = _validated_direct_proof(hit, proof_units)
    if direct is not None:
        return direct
    overlap = _overlapping_proof(hit, proof_units)
    if overlap is not None:
        return overlap
    if hit.chunk_id is not None:
        return hit.chunk_id, hit.paper_id
    return None


def normalize(hits: list[SignalHit], *, proof_units: ProofUnitsRepo) -> list[Candidate]:
    """Merge signal hits by proof-level identity, retaining each signal's best rank."""

    merged: dict[str, Candidate] = {}
    for hit in hits:
        key = _candidate_key(hit, proof_units)
        if key is None:
            continue
        candidate_id, paper_id = key
        candidate = merged.get(candidate_id)
        if candidate is None:
            candidate = Candidate(candidate_id=candidate_id, paper_id=paper_id)
            merged[candidate_id] = candidate
        previous = candidate.per_signal_rank.get(hit.signal)
        if previous is None or hit.rank < previous:
            candidate.per_signal_rank[hit.signal] = hit.rank
    return [merged[candidate_id] for candidate_id in sorted(merged)]
