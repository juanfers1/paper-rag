# ADR-032 — Lean as a deterministic, separate step; `require_tool_execution` relaxed

Status: accepted (PR-4). Owner decision, departing from spec §7 for the `formalization` task only.

Spec §7 originally required `require_tool_execution: true` for any task that expects a model to
invoke tools. The owner's PR-4 decision: Lean compilation is **not** a model tool call. It is a
deterministic subprocess step that the `formalization` engine runs itself, entirely outside any
model's tool-calling loop, after statement generation completes. The model only ever produces
text (the interpretation and the candidate Lean source); the engine — never the model —
invokes the compiler and interprets its exit code, timeout, and axiom output.

Consequently `config.yaml`'s `tasks.formalization.require_tool_execution` is set to `false`.
This keeps model behavior fully deterministic and independently auditable, and avoids trusting
a model-orchestrated tool call for something security-sensitive (running untrusted, model-
generated source code). The sandbox properties that make this safe are recorded in ADR-033.
