# ADR-038 — Query-mode selection is a per-request override, validated server-side

Status: accepted (PR-5).

The Ask surface lets the operator pick `baseline` or `fusion` and a collection per request,
defaulting to `config.retrieval.mode` and the configured collection. `fusion` requires
`FusionDeps`; when the fusion signals cannot be wired the GUI renders a clear message
instead of failing. The chosen mode and collection are recorded in the existing `ask` job
metadata (`retrieval_mode`) for traceability — no new job type, no new status, no engine
semantics change. The CLI's `--mode` flag (`cli.py:ask_command`) is the prior art; this ADR
merely exposes the same choice in the GUI.
