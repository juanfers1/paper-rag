"""Plain, deterministic Reciprocal Rank Fusion (ADR-019)."""

from __future__ import annotations

from paper_rag.db.repos import ProofUnitsRepo
from paper_rag.retrieval.candidates import Candidate, normalize
from paper_rag.retrieval.signals import SignalHit


def rrf_fuse(
    ranklists: dict[str, list[SignalHit]],
    *,
    k: int,
    proof_units: ProofUnitsRepo,
) -> list[Candidate]:
    """Fuse signal rankings with ``sum(1 / (k + rank))`` and stable ties."""

    if k <= 0:
        raise ValueError("RRF k must be > 0")
    hits: list[SignalHit] = []
    for signal, ranklist in sorted(ranklists.items()):
        for hit in ranklist:
            if hit.signal != signal:
                raise ValueError(
                    f"ranklist key {signal!r} does not match hit signal {hit.signal!r}"
                )
            hits.append(hit)
    candidates = normalize(hits, proof_units=proof_units)
    for candidate in candidates:
        candidate.fused_score = sum(1.0 / (k + rank) for rank in candidate.per_signal_rank.values())
    return sorted(
        candidates, key=lambda candidate: (-candidate.fused_score, candidate.candidate_id)
    )
