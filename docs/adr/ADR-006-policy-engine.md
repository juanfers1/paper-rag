# ADR-006 — Policy engine

Status: accepted (PR-0)

A pure decision layer in front of all generation: input (task name, optional collection, config) → `RoutingDecision` (ordered model chain, per-model params, budget, `fallback_allowed`). Collection `allowed_providers` filtering happens here, before routing and before fallback. Evaluation tasks always get `fallback_allowed=False` (spec §10–11). Decisions are logged with reasons.
