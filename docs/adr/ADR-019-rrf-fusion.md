# ADR-019 — RRF fusion

Status: accepted (PR-2)

Plain unweighted RRF: `score(c) = Σ_signals 1/(k + rank_s(c))`,
`k` from config (`retrieval.fusion.k`, default 60), ranks 1-based, candidates absent from
a signal contribute nothing. Ties broken deterministically by candidate id. No per-signal weights
in v0 (they are tuning surface for later, recorded in backlog). Fused output records, per
candidate, the contributing signals and their ranks — the report must be able to say *why* a
candidate ranked where it did (§4.4 traceability applied to retrieval).
