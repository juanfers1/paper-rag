# Handoff 04 — Planner Note: ProofUnit Span Overlap in Zero-Shot Segmentation

**Author:** Sol (Implementer) & Human Owner  
**Target:** Claude Fable 5 (Planner)  
**Date:** July 18, 2026  
**Context:** Empirically observed behavior during testing of PR-1 segmentation with open models (`opencode-go/glm-5.2`).

---

## 1. Finding & Empirical Evidence

When running `paper-rag segment run` on short academic papers using non-Claude models (such as `opencode-go/glm-5.2`), the LLM occasionally returns identical ranges for both the statement and proof spans:

```json
{
  "statement_span": [142, 280],
  "proof_span": [142, 280],
  "statement_kind": "proposition"
}
```

Because `SegmentationProposal` in PR-1 enforces a strict invariant (`statement_span[1] <= proof_span[0]`), the Pydantic validator raises:
`MalformedResponseError: statement_span must end before proof_span begins`

## 2. Current Protective Behavior

PR-1's current behavior is **correct and protective**:
* It rejects the response rather than writing overlapping, corrupted ProofUnits to `data/paper_rag.sqlite3`.
* It marks the job as `failed` with `MalformedResponseError` in SQLite, keeping the database clean.

## 3. Recommendations for Future PRs (PR-2+)

For Fable 5's consideration when planning future PRs:

1. **Prompt Enhancement**: Include few-shot JSON examples in the system prompt explicitly illustrating disjoint spans (e.g. `statement_span: [100, 200], proof_span: [201, 400]`).
2. **Span Relaxer / Normalizer**: In `_parse_proposals`, if `statement_span == proof_span`, automatically split or adjust the spans (or convert to a zero-length `proof_span: [end, end]`) before validation.
3. **Recorded in Backlog**: This item has been added to `docs/backlog.md`.
