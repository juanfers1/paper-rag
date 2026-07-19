# ADR-020 — Candidate normalization

Status: accepted (PR-2)

Signals rank different carriers (chunks, units, cards).
Before fusion every hit is normalized to a `Candidate`: `proof_id` when the carrier is or overlaps
a validated ProofUnit (reusing the ADR-016 span-overlap rule, parser-version checked), else the
chunk id. Two carriers normalizing to the same candidate merge by best rank per signal. Hit rules
stay as in PR-1: v0 golden sets judge by paper/span-hint, v1 by proof-id overlap — fusion changes
*ranking*, never *judging*.
