# ADR-022 — Re-evaluation and comparison reports

Status: accepted (PR-2)

New eval task `retrieval-fusion` runs the
three signals + RRF (+ gate) over a golden dataset, persisting per-signal results (signal =
`statement` | `technique` | `lexical`) *and* fused results (signal = `rrf`) in
`retrieval_results`, same resumability semantics as PR-1 runs. `paper-rag eval compare
<run-id> <run-id> ...` renders a side-by-side Markdown table (hit@5, MRR, correct abstentions,
false matches on no_match, per-signal contribution, latency) across runs of the *same dataset*
— refusing cross-dataset comparisons. Reproducibility fields (config hash, git commit, prompt
version, parser version) appear per column.

Amendment (owner, PR-2 P0 approval): the gate config snapshot persisted in the run summary is
load-bearing for the compare report — `eval compare` renders gate settings per column so two
runs with different gate configs are never silently compared as equivalents.
