# ADR-027 — Grounded hinting through fusion and gate

Status: accepted (PR-3)

A Socratic session calls `fused_retrieve` exactly once at start over the statement plus user
progress. Candidate IDs are frozen into its turn records, so all levels use one evidence boundary
and sessions never silently re-retrieve. Starting again after index changes creates a new session.

When the experimental gate accepts, N1–N4 may use the frozen validated ProofUnits and technique
cards. When it abstains, the session is ungrounded: N1 alone may generate generic orientation and
must explicitly say that no analogous corpus material was found; N2–N4 return actionable refusals
without constructing or calling a provider. All generation routes through
`generate_with_policy("proof_guidance", ...)`; retrieval and guard checks make zero provider calls.
