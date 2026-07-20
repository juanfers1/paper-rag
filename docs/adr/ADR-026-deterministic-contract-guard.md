# ADR-026 — Deterministic hint-contract guard

Status: accepted (PR-3)

`check_contract` runs after generation but before a hint is displayed or marked passed. It performs
deterministic checks only: contiguous verbatim overlap with retrieved proof text (eight or more
tokens at N1–N2, twenty or more at N3), retrieved technique-name mention at N1, and fenced
math/derivation or enumerated proof-step heuristics at N1. N4 permits cited statement text but still
inherits its contract against complete proofs.

The owner selected fail-closed handling with no automatic retry. A violation persists the generated
turn with `guard_passed=0` and its full `GuardViolation` records; the generation job remains
`succeeded` because the call happened. The CLI displays a safe refusal naming violation classes,
never the withheld hint. A manual re-request is explicit and auditable; silent retry cost and prompt
defects are not hidden. False positives remain inspectable from stored violation details.
