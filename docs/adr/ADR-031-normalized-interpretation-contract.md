# ADR-031 — Normalized interpretation contract

Status: accepted (PR-4)

Before any Lean is generated, the model proposes a `NormalizedInterpretation
{informal_statement, hypotheses: [...], conclusion, math_objects: [...]}` from the user's raw
theorem statement. This is displayed to the human, who must explicitly confirm it — optionally
editing it first — before statement generation proceeds (ADR-034: never auto-confirmed). This
mirrors the Socratic engine's frozen-context pattern (ADR-027): the interpretation is resolved
once per session and frozen for every later step, so statement generation, elaboration, and any
future proof step all work from the same confirmed understanding of what is being proved.
