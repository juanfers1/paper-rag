# PR-3 delivery note

## Summary

PR-3 delivers a local, traceable Socratic tutoring loop with strict N1–N4 escalation, executable
disclosure contracts, deterministic fail-closed leak checks, frozen fusion grounding, an explicit
USD 1.00 default session cap, unlock-level telemetry, guarded multi-model evaluation, model-blind
human review, and the complete CLI/runbook workflow.

The owner’s three decisions are pinned in validated configuration and tests:

- escalation is monotonic and may advance by at most one level;
- guard violations are withheld with no automatic retry;
- `max_cost_per_session_usd` defaults to `1.00` and can be overridden explicitly for a command.

The architecture was adapted in these bounded ways:

- append-only migration `0005_socratic_sessions.sql` adds only the two planned canonical tables,
  `socratic_sessions` and `socratic_turns`;
- statement, progress, and hint content remain in local SQLite; jobs/provider calls keep hashes,
  IDs, guard reports, and provenance rather than prompt text;
- live sessions and `socratic-hints` evaluation share context resolution, prompt rendering,
  ungrounded notices, and the exact deterministic guard;
- the shared provider registry accepts a validated per-request `prompt_template_version`, so jobs
  and idempotency keys persist `hint_v1_n1` through `hint_v1_n4` while the registry still validates
  the `hint_v1` prompt family;
- provider registries are lazy for live and evaluation paths, preserving zero construction/calls
  when an ungrounded higher-level hint is refused;
- manual retries that re-key because config changed retain session job lineage, all guard reports,
  and all provider-call costs in telemetry;
- Socratic evaluation reports use stable `model-1`, `model-2`, … labels; blind JSONL additionally
  excludes all model/provider fields and includes the exact contract instructions.

Not implemented: interactive REPL mode, silent/automatic guard retries, an LLM judge, learned
escalation, automatic prompt/contract tuning, definitive gate calibration, formalization or Lean,
concepts/discovery, GUI, MCP, authentication, Postgres, or deployment. Those boundaries remain in
`docs/backlog.md` or the subsequent roadmap.

Pending risks:

- the owner’s ×50 real-corpus validation, `analogies-v1` comparison, gate-threshold selection, and
  real-corpus Socratic trial were not fabricated; fixtures prove mechanics, not corpus quality;
- the guard is deliberately heuristic: it can produce false positives and cannot prove that an N4
  output is incomplete, so model-blind human scoring remains authoritative;
- statement, progress, and hint text are local plaintext SQLite state and inherit the workstation’s
  file-access, encryption, and backup posture;
- when verified pricing or provider token counts are unavailable, costs remain unknown and the
  cap cannot claim a precise monetary bound for those calls;
- a CLI cap override does not mutate `config.yaml`; an operator continuing under the raised cap
  must pass it again on the later `socratic hint` command;
- statement/card indexes still require explicit synchronization after canonical corpus changes;
- acceptance made no live provider call and downloaded no external embedding model.

## Main files modified

- `migrations/0005_socratic_sessions.sql` — session/turn persistence and constraints.
- `src/paper_rag/config/schema.py` and `config.yaml` — owner-selected policy defaults and
  validation.
- `src/paper_rag/db/repos.py` — narrow session, turn, lineage, and evaluation persistence methods.
- `src/paper_rag/socratic/contracts.py` — N1–N4 contracts as data and review instructions.
- `src/paper_rag/socratic/prompts.py` — four prompt templates and guaranteed ungrounded notice.
- `src/paper_rag/socratic/guard.py` — deterministic overlap, technique, and proof-step checks.
- `src/paper_rag/socratic/engine.py` — frozen grounding, strict escalation, jobs, cost cap,
  fail-closed display, manual retry, and unlock recording.
- `src/paper_rag/socratic/telemetry.py` — unlock, overshoot, refusal, guard-attempt, corpus, and
  per-session cost reporting.
- `src/paper_rag/eval/socratic_runner.py` — resumable `(example, model, level)` benchmark runner.
- `src/paper_rag/eval/blind_review.py` and `report.py` — guard-annotated blind export and
  per-level/model rates with anonymized labels.
- `src/paper_rag/providers/registry.py` — validated per-request prompt-template provenance.
- `src/paper_rag/cli.py` — `socratic start|hint|unblocked|show|list|report` and
  `eval run --task socratic-hints --levels`.
- `docs/runbooks/pr3-socratic-loop.md` — source-independent operator and review workflow.
- `tests/test_socratic_*.py`, `test_e2e_socratic.py`, `test_cli.py`, `test_db.py`, and
  `test_architecture_invariants.py` — contract, persistence, policy, privacy, lazy-provider,
  telemetry, migration, CLI, and end-to-end coverage.

## Commands executed

```text
/Users/juanfers1/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest
.venv/bin/python -m pytest tests/test_db.py::test_migrate_from_empty_then_idempotent tests/test_db.py::test_migrate_pr2_database_to_pr3 tests/test_e2e_socratic.py tests/test_cli.py::test_cli_socratic_session_and_guarded_eval_flow
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/mypy
.venv/bin/paper-rag --help
.venv/bin/paper-rag socratic --help
.venv/bin/paper-rag socratic start --help
.venv/bin/paper-rag socratic hint --help
.venv/bin/paper-rag socratic unblocked --help
.venv/bin/paper-rag socratic show --help
.venv/bin/paper-rag socratic list --help
.venv/bin/paper-rag socratic report --help
.venv/bin/paper-rag eval run --help
```

## Results

- Python: 3.12.13 in the project virtual environment.
- Pytest: 207 passed; the default suite is network-free.
- Ruff lint: passed.
- Ruff formatting: passed for 91 files.
- Mypy: passed for 63 production source files.
- Empty database migration 0001→0005: passed and was idempotent.
- Simulated PR-2 database upgrade 0001/0002/0003/0004→0005: passed.
- Fixture session flow start→N1→N2→unblocked at N2: passed with a real registry and fake
  transport; strict skip and post-unlock failure paths also passed.
- Gate-abstain higher-level refusal: passed with zero provider registry construction and calls in
  both live and evaluation paths.
- Session cap pause/resume, guard failure/manual retry, cross-config job lineage, and complete cost
  accounting: passed.
- Guarded hint benchmark: persisted/resumed each model-level tuple, isolated retrieval/generation
  failures, invalidated model mismatch, rendered guard rates, and exported model-blind contract
  review rows.
- Coverage percentage: not collected; no coverage gate is configured.
- Development database: acceptance used isolated pytest temporary databases, not owner corpus
  state.
- Example reports: generated and asserted by `tests/test_e2e_socratic.py` and
  `tests/test_socratic_telemetry.py`; reproducible commands and destinations are in the PR-3
  runbook.

## Next PR recommended

```text
PR-4 — Statement formalization F1, Lean sandbox, normalized interpretation, and STATEMENT_ELABORATED
```
