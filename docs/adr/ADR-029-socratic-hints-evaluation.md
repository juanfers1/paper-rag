# ADR-029 — Socratic-hints evaluation runs

Status: accepted (PR-3)

`eval run hint-bench-v0 --task socratic-hints --models-config routing.yaml
[--levels 1,2,3]` extends the type-B evaluation path. Each `(example, model, level)` uses the same
contract, prompt, fusion grounding, gate, and deterministic guard as live sessions. Results use the
`model_output` signal with level and `GuardReport` metadata, resume independently per tuple, and
isolate one tuple's failure without stopping the run.

Blind exports remain model-blind and include guard reports beside the §11.3 human-rubric fields.
Guard flags are model-agnostic pre-screens, not an automatic judge. Requested-versus-effective model
mismatch invalidates the run through the existing type-B invariant. Reports add guard-violation rates
per level and anonymized model key; no LLM judge or automatic contract tuning is introduced.
