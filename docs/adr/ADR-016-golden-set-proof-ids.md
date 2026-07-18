# ADR-016 — Golden set A migration to proof IDs

Status: accepted (PR-1)

`analogies-v1` positives identify validated ProofUnits with `proof_id`. A v0 paper/span positive
maps only when its span hint is found in a validated unit's statement or proof text; ambiguous
matches are retained, while unchecked or unmatched positives go to `needs-annotation.jsonl`.
The tool never guesses.

V0 remains importable. For v1, a retrieved chunk is positive when its character span overlaps the
referenced unit and both were produced by the same parser version.
