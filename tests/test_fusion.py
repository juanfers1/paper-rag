from __future__ import annotations

from typing import Any, cast

import pytest

from paper_rag.db import ProofUnitsRepo
from paper_rag.retrieval import SignalHit, normalize, rrf_fuse


class FakeProofUnits:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = {str(row["id"]): row for row in rows}

    def get(self, unit_id: str) -> dict[str, Any] | None:
        return self.rows.get(unit_id)

    def list_for_paper(
        self,
        paper_id: str,
        *,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        return [
            row
            for row in self.rows.values()
            if row["paper_id"] == paper_id and (status is None or row["status"] == status)
        ]


def proof_repo(*rows: dict[str, Any]) -> ProofUnitsRepo:
    return cast(ProofUnitsRepo, FakeProofUnits(list(rows)))


def unit(
    unit_id: str,
    *,
    start: int = 10,
    end: int = 40,
    paper_id: str = "paper-1",
    parser_version: str = "parser-v1",
    status: str = "validated",
) -> dict[str, Any]:
    return {
        "id": unit_id,
        "paper_id": paper_id,
        "char_start": start,
        "char_end": end,
        "parser_version": parser_version,
        "status": status,
    }


def hit(
    signal: str,
    rank: int,
    *,
    proof_id: str | None = None,
    chunk_id: str | None = None,
    start: int = 0,
    text: str = "x" * 50,
    paper_id: str = "paper-1",
    parser_version: str = "parser-v1",
) -> SignalHit:
    return SignalHit(
        signal=signal,  # type: ignore[arg-type]
        rank=rank,
        score=1.0 / rank,
        paper_id=paper_id,
        chunk_id=chunk_id,
        proof_id=proof_id,
        text=text,
        start_index=start,
        parser_version=parser_version,
    )


def test_normalize_merges_direct_and_overlapping_carriers_by_best_rank() -> None:
    repo = proof_repo(unit("pu-1"))
    candidates = normalize(
        [
            hit("lexical", 3, chunk_id="chunk-a"),
            hit("lexical", 1, chunk_id="chunk-b"),
            hit("statement", 2, proof_id="pu-1", text="statement", start=10),
            hit("technique", 4, proof_id="pu-1", text="technique", start=10),
        ],
        proof_units=repo,
    )

    assert len(candidates) == 1
    assert candidates[0].candidate_id == "pu-1"
    assert candidates[0].per_signal_rank == {"lexical": 1, "statement": 2, "technique": 4}
    assert candidates[0].fused_score == 0.0


def test_normalize_uses_greatest_overlap_and_parser_version() -> None:
    repo = proof_repo(
        unit("pu-a", start=0, end=15),
        unit("pu-b", start=10, end=45),
        unit("pu-old", start=0, end=50, parser_version="old"),
    )
    candidate = normalize(
        [hit("lexical", 1, chunk_id="chunk-1", start=5, text="x" * 30)],
        proof_units=repo,
    )[0]
    assert candidate.candidate_id == "pu-b"

    unmatched = normalize(
        [
            hit(
                "lexical",
                1,
                chunk_id="chunk-old",
                parser_version="other",
            )
        ],
        proof_units=repo,
    )[0]
    assert unmatched.candidate_id == "chunk-old"


def test_rrf_math_is_explainable_and_ties_use_candidate_id() -> None:
    repo = proof_repo(unit("pu-a"), unit("pu-b"), unit("pu-c"))
    fused = rrf_fuse(
        {
            "statement": [
                hit("statement", 1, proof_id="pu-a"),
                hit("statement", 2, proof_id="pu-b"),
            ],
            "technique": [hit("technique", 1, proof_id="pu-a")],
            "lexical": [hit("lexical", 1, proof_id="pu-c")],
        },
        k=60,
        proof_units=repo,
    )

    assert [candidate.candidate_id for candidate in fused] == ["pu-a", "pu-c", "pu-b"]
    assert fused[0].fused_score == pytest.approx(2 / 61)
    assert fused[0].per_signal_rank == {"statement": 1, "technique": 1}
    assert fused[1].fused_score == pytest.approx(1 / 61)
    assert fused[2].fused_score == pytest.approx(1 / 62)

    ties = rrf_fuse(
        {
            "lexical": [
                hit("lexical", 1, chunk_id="chunk-b", start=100),
                hit("lexical", 1, chunk_id="chunk-a", start=100),
            ]
        },
        k=60,
        proof_units=proof_repo(),
    )
    assert [candidate.candidate_id for candidate in ties] == ["chunk-a", "chunk-b"]


@pytest.mark.parametrize("k", [1, 10, 60, 1000])
def test_two_signal_top_one_beats_any_single_signal_top_one(k: int) -> None:
    repo = proof_repo(unit("pu-consensus"), unit("pu-single"))
    fused = rrf_fuse(
        {
            "statement": [hit("statement", 1, proof_id="pu-consensus")],
            "technique": [hit("technique", 1, proof_id="pu-consensus")],
            "lexical": [hit("lexical", 1, proof_id="pu-single")],
        },
        k=k,
        proof_units=repo,
    )
    assert fused[0].candidate_id == "pu-consensus"
    assert fused[0].fused_score > fused[1].fused_score


def test_rrf_rejects_invalid_k_and_mislabeled_ranklists() -> None:
    repo = proof_repo(unit("pu-1"))
    with pytest.raises(ValueError, match="k must be"):
        rrf_fuse({}, k=0, proof_units=repo)
    with pytest.raises(ValueError, match="does not match"):
        rrf_fuse(
            {"lexical": [hit("statement", 1, proof_id="pu-1")]},
            k=60,
            proof_units=repo,
        )
