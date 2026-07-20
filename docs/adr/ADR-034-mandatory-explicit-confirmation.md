# ADR-034 — Human confirmation is mandatory and explicit

Status: accepted (PR-4). Owner decision §Q4.

The CLI always requires an explicit confirm command for the proposed `NormalizedInterpretation`,
with an optional edit path before confirming. `FormalizationConfig.auto_confirm_interpretation`
is pinned `Literal[False]` in the config schema — there is no configuration value that can skip
human confirmation. This matches the Socratic guard's fail-closed posture (ADR-026): a
convenience shortcut here would mean statement generation and elaboration proceed from an
un-reviewed understanding of the user's theorem, defeating the purpose of the interpretation
step.
