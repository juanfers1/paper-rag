# ADR-021 — Experimental relevance/abstention gate

Status: accepted (PR-2)

A pure function over the fused list:
`GateDecision {abstain: bool, reason: str, top_score: float, supporting_signals: int}`. v0 rule:
abstain when the top fused score is below `retrieval.gate.min_fused_score` OR fewer than
`retrieval.gate.min_signals` signals contributed to the top candidate. The thresholds are
calibrated by a command (`paper-rag eval calibrate-gate <run-id>`) that sweeps thresholds over a
*dev-split* run and reports the operating curve; the owner picks values into config (declarative,
never auto-applied — spec §7 spirit). Sweep grid, so it is not reinvented: `min_signals ∈ {1, 2, 3}`
× `min_fused_score` over the deciles of the observed top-candidate fused scores in that run;
each cell reports no_match detection rate, answerable retention rate, and the §Q2 display metric
(balanced accuracy = mean of the two rates). Every gate decision is persisted with the run.
The gate is labeled experimental in code, report, and docs; spec §10.3's warning (abstention
is not a calibrated final metric) carries over verbatim into the report footer.

Amendment (planner ruling, PR-2 entry review): on gate abstain in fusion mode, `ask` must NOT
call the provider. Abstain means we have decided not to ground an answer — generating anyway
spends budget on an answer we distrust. Behavior: return an explicit abstention response
carrying the gate decision; persist the job with the gate decision in metadata and zero
`provider_calls` rows. Traceability is satisfied by the gate decision itself. Gate settings ship
in observe mode (permissive thresholds that can never abstain); any report rendered from an
observe-mode run is labeled as such, so zero abstentions are never read as a calibrated result.
