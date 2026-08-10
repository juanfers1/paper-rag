"""Local orchestration for the three retrieval signals, RRF, and gate."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

from paper_rag.collection_scope import CollectionScope
from paper_rag.config import RetrievalConfig
from paper_rag.db import ProofUnitsRepo
from paper_rag.retrieval.candidates import Candidate
from paper_rag.retrieval.fusion import rrf_fuse
from paper_rag.retrieval.gate import GateDecision, evaluate_gate
from paper_rag.retrieval.signals import RetrievalSignal, SignalHit


@dataclass(frozen=True)
class FusionDeps:
    config: RetrievalConfig
    signals: dict[str, RetrievalSignal]
    proof_units: ProofUnitsRepo


class FusionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[Candidate]
    ranklists: dict[str, list[SignalHit]]
    gate: GateDecision


def fused_retrieve(query: str, *, deps: FusionDeps, scope: CollectionScope) -> FusionResult:
    """Run configured local signals, fuse them, and evaluate the experimental gate."""

    ranklists: dict[str, list[SignalHit]] = {}
    for signal_name in deps.config.fusion.signals:
        signal = deps.signals.get(signal_name)
        if signal is None:
            raise ValueError(f"configured retrieval signal is not wired: {signal_name}")
        if signal.name != signal_name:
            raise ValueError(
                f"retrieval signal key {signal_name!r} does not match implementation "
                f"name {signal.name!r}"
            )
        ranklists[signal_name] = [
            hit
            for hit in signal.retrieve(query, deps.config.top_k, scope=scope)
            if scope.allows_paper(hit.paper_id)
        ]
    candidates = [
        candidate
        for candidate in rrf_fuse(
            ranklists,
            k=deps.config.fusion.k,
            proof_units=deps.proof_units,
        )
        if scope.allows_paper(candidate.paper_id)
    ][: deps.config.top_k]
    return FusionResult(
        candidates=candidates,
        ranklists=ranklists,
        gate=evaluate_gate(candidates, deps.config.gate),
    )
