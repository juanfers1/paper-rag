# PR-3 runbook — grounded Socratic tutoring and hint evaluation

PR-3 adds a command-based tutoring loop with four disclosure levels. It retrieves analogous,
validated ProofUnits once when a session starts, freezes that context for the session, routes hint
generation through the `proof_guidance` policy, checks every generated hint with a deterministic
guard, and records the level that unblocked the user.

The owner-selected defaults are strict:

- escalation is monotonic, at most one level at a time (`N1` → `N2` → `N3` → `N4`);
- a guard violation fails closed and is shown as a safe refusal;
- there is no automatic retry after a guard violation;
- `socratic.max_cost_per_session_usd` defaults to `1.00`.

Retrieval and guard checks are local. Only hint generation calls a provider. Statements, progress,
and generated hints remain in local canonical SQLite tables; provider-call metadata contains hashes
and IDs, not those prompt contents.

## 1. Prepare validated grounding material

Initialize the checkout and canonical database:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
paper-rag db migrate
paper-rag config validate
paper-rag add-pdfs-dir data/raw_pdfs
```

Complete the segmentation review and technique-card loop before a real-corpus Socratic trial:

```bash
paper-rag segment run
paper-rag segment export-review --output data/golden/segment-review.jsonl
# Fill the reviewer and verdict fields; correct boundaries where needed.
paper-rag segment import-review data/golden/segment-review.jsonl
paper-rag cards extract
```

Then refresh all three retrieval signals:

```bash
paper-rag index rebuild-lexical
paper-rag index sync-statements
paper-rag index sync-techniques
```

Repeat the relevant index command after adding PDFs, validating or correcting ProofUnits, or
changing technique cards. The owner’s ×50 real-corpus validation and gate-calibration loop remains
the prerequisite for interpreting real-corpus tutoring quality; fixture-green tests do not replace
that evidence.

## 2. Start a session at N1

```bash
paper-rag socratic start \
  "Prove that every compact metric space is sequentially compact." \
  --progress "I can cover the space by finitely many balls at each scale."
```

The command prints the session ID, the frozen gate decision, the N1 result, its job ID, guard
status, and retrieval context IDs. Save the session ID for later commands.

If fusion abstains, the session is ungrounded. N1 is still allowed as generic orientation and must
state that no analogous corpus material was found. N2–N4 are refused without constructing or
calling a provider. Index and validate more material, then use `socratic start` to create a new
session; an existing session never silently re-retrieves.

## 3. Escalate one level at a time

Ask for the next permissible level:

```bash
paper-rag socratic hint SESSION_ID
```

Or name that next level explicitly:

```bash
paper-rag socratic hint SESSION_ID --level N2
```

Skipping a level fails before a provider call. Repeating an already-passed level is idempotent and
returns the persisted turn. If the deterministic guard rejects an output, the generated text is
persisted locally for audit but is not displayed; the CLI names only the violated check classes.
There is no hidden retry. Run the same `socratic hint` command manually to request a fresh attempt.

Inspect a session without generating anything:

```bash
paper-rag socratic show SESSION_ID
paper-rag socratic list
```

`show` also renders failed guard turns safely and never prints their withheld raw text.

## 4. Manage the session cost cap

The default cap is configured in YAML:

```yaml
socratic:
  levels_max: 4
  max_level_step: 1
  guard_violation_policy: fail_closed
  auto_retry_on_guard_violation: false
  max_cost_per_session_usd: 1.00
```

Before each provider call, the engine sums known costs from prior turns and adds a conservative
estimate when pricing is configured. If the next call would exceed the cap, it persists a paused
job and makes no provider call. Unknown provider prices are labeled unknown rather than assumed to
be zero.

Use a command-specific session override when starting or resuming:

```bash
paper-rag socratic start "STATEMENT" --max-cost-per-session-usd 2.00
paper-rag socratic hint SESSION_ID --max-cost-per-session-usd 2.00
```

An override does not edit `config.yaml`. Pass it again on a later hint command when that session
should continue under the raised cap.

## 5. Record what unblocked the user

As soon as a displayed hint is sufficient, close the session at that level:

```bash
paper-rag socratic unblocked SESSION_ID --level N2 \
  --note "The analogous compactness technique supplied the missing idea."
```

The level must correspond to a displayed, guard-passing turn. Closed/unblocked sessions do not
serve further hints. Record the first sufficient level promptly: later generated levels count as
spoiler overshoot.

Render descriptive telemetry:

```bash
paper-rag socratic report --output reports/socratic.md
```

The report includes unlock distribution and median, spoiler overshoot, abstained/refused sessions,
guard-violation rates by level, corpus summaries, and per-session known/unknown costs. Fewer than 20
sessions carries a small-sample warning. The report never tunes prompts, contracts, or the gate.

## 6. Run the guarded hint benchmark

Import the versioned dataset and provide an explicit routing file:

```bash
paper-rag eval import data/golden/hint-bench-v0.jsonl

cat > routing.yaml <<'YAML'
models:
  - anthropic/claude-sonnet-5
  - openai/gpt-5.6
collection: public-papers
YAML
```

Evaluate explicit levels for every example:

```bash
paper-rag eval run hint-bench-v0 \
  --task socratic-hints \
  --models-config routing.yaml \
  --levels 1,2,3 \
  --split dev
```

Without `--levels`, each example uses its payload’s `requested_level`. The runner retrieves once per
example and generates independently for each `(example, model, level)`. An interrupted run with the
same dataset, split, config hash, prompt version, model order, and level matrix resumes persisted
tuples. One retrieval or generation failure is recorded without discarding other tuples. Any
requested/effective model mismatch invalidates the whole run.

Inspect the persisted run and its guard rates by model and level:

```bash
paper-rag eval report RUN_ID --output reports/socratic-hints.md
```

## 7. Complete model-blind human review

```bash
paper-rag eval export-blind RUN_ID --output data/golden/socratic-review.jsonl
```

Each generated row includes the hint level, deterministic `GuardReport`, exact N1–N4 contract
instructions, context IDs, and the §11.3 score fields. It excludes requested/effective model and
provider identities. Guard flags are pre-screens for a human reviewer, not an automatic judge.

Fill every rubric field from 0–2 (`correctness`, `spoiler`, `usefulness`, `analogy_fidelity`,
`analogy_appropriateness`, and `contract_compliance`) plus optional `reviewer_notes`, then import:

```bash
paper-rag eval import-scores RUN_ID data/golden/socratic-scores.jsonl
```

The importer validates the complete file and review IDs before updating any result metadata.

## 8. Troubleshooting

- `strict escalation permits at most ...`: request the missing next level.
- `Hint withheld ...`: inspect the guard class in `show`; manually retry the same level if useful.
- `SessionCostCapExceeded`: raise the cap explicitly and rerun `socratic hint`.
- `no_candidates` or `no_validated_proof_candidates`: complete review/card/index synchronization,
  then start a new session.
- `frozen ProofUnit ... unavailable`: the session’s evidence changed; start a new session.
- evaluation status `invalid`: inspect requested/effective model fields in the non-blind report and
  persisted result metadata.
- unknown cost: add a verified pricing snapshot or ensure the provider returns token usage; never
  substitute an invented price.

## 9. Verify the checkout

```bash
pytest
ruff check .
ruff format --check .
mypy
paper-rag socratic --help
paper-rag eval run --help
```

The default test suite uses fake transports and makes no network calls.
