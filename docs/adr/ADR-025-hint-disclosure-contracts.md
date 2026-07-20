# ADR-025 — N1–N4 hint disclosure contracts

Status: accepted (PR-3)

Hint disclosure rules are executable data, not prompt prose alone. `HintContract` and `CONTRACTS`
define one monotonic ladder, while prompt templates `hint_v1_n1` through `hint_v1_n4` render the
same rules for generation and a shared export helper renders them for human review instructions.

- **N1 — Orientation:** may restate the goal, ask one guiding question, and name a broad area; must
  not name a retrieved technique, cite or quote retrieved material, or provide a proof step.
- **N2 — Technique pointer:** may name expected techniques and identify an analogous source by title
  and statement reference; must not explain execution, quote proof text, or give the user's steps.
- **N3 — Analogy walkthrough:** may explain an analogous proof's technique and map correspondences;
  must not perform the user's proof steps.
- **N4 — Concrete step:** may give one next concrete proof step; must not provide a complete proof.

The owner selected strict monotonic escalation with `max_level_step=1`; skipping levels is rejected
because it would blind unlock telemetry. The §11.3 `contract_compliance` rubric is scored against
these exact definitions.
