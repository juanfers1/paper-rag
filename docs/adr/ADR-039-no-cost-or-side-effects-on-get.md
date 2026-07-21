# ADR-039 — No cost or side effects on GET; state-changing actions are explicit, cost-previewed POSTs

Status: accepted (PR-5). Owner decision §Q5.

Every `GET` is a pure, side-effect-free read. Anything that spends provider budget or
mutates state (ask generation, Socratic hint, formalization step/elaboration) is a `POST`
behind an explicit two-step **preview → confirm** flow that shows the model chain and
`engine.estimate_request_cost` estimate first.

`CostPreview.estimate_usd` is the **sum across the routed chain** (primary + every fallback
that would actually run), each estimated via `PolicyEngine.estimate_request_cost`; `None`
propagates if any model in the chain lacks a declared `PricingSnapshot` (spec §8.4: never
invent prices). This mirrors the fail-closed confirm posture of ADR-034, whose mandatory
interpretation confirmation the GUI preserves byte-identical, and keeps existing cost caps
(ADR-035, per-job/per-request/per-session budgets) authoritative — the preview is
informational, the caps still bind at the engine.
