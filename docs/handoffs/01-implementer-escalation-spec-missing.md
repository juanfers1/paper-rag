# Escalation 01 — Implementer → Planner/Human (spec unavailable)

Blocking milestone: none (work proceeded; every spec-deferred point resolved with a flagged decision below).

Question (one sentence): `docs/specs/pr0.md` was not provided at implementation time — do the decisions below match the spec?

Why the spec/plan doesn't answer it: the plan (§0.2) makes the spec top-precedence and defers several details to it; the human owner directed implementation to proceed from the plan alone.

## Spec-deferred decisions taken (each needs owner confirmation)

1. **SQLite schema (spec §5).** Tables designed from plan §4.2 repositories + the provenance column list. See `migrations/0001_init.sql`.
2. **Default `config.yaml` (spec §7).** Two providers (`anthropic`, `opencode` as openai-compatible), models `claude-sonnet` and `opencode-default`, tasks `ask` (fallback allowed) and `eval_ask` (evaluation kind, fallback disabled). Pricing snapshots are placeholders the owner must update.
3. **`collections` config section (spec §9).** Plan §4.4 requires `collection.allowed_providers` but §4.1 doesn't say where collections live; added an optional `collections:` mapping to `AppConfig`. Flagged as an interface extension, not a change.
4. **Golden-set JSONL schema (spec §10, incl. 10.4).** One example per line: `{id, question, answerable, positives: [{paper_id, span_hint?}], hints?}`; `span_hint = {quote?, page?, chunk_index?}`; `hints` is an open `{kind: payload}` mapping validated as non-empty strings → JSON values. `answerable=false` ⇒ `positives` must be empty; `answerable=true` ⇒ ≥1 positive.
5. **Abstention rule for baseline_v0.** Predict abstain iff no hit scores ≥ `ABSTAIN_SCORE_THRESHOLD` (0.35 cosine similarity) — a documented v0 heuristic, constant in `eval/runner.py`.
6. **Commit messages (spec §16).** Spec's commit list unavailable; used `PR-0 M<N>: <summary>` matching plan §5 milestone-to-commit mapping.
7. **Budget enforcement semantics.** Pre-call worst-case estimate (prompt chars/4 as input tokens + full `max_tokens` as output at the model's pricing snapshot) checked against `max_cost_per_request`; exceeding it raises/falls through per fallback rules.
8. **Python version at test time.** ADR-001 requires ≥3.12; the sandbox used for implementation only had 3.10 (toolchain downloads blocked). Code avoids 3.12-only syntax and the suite was run green on 3.10 via pytest `pythonpath`; owner must re-run `pip install -e ".[dev]" && pytest` on 3.12. `sentence-transformers`/`chromadb` heavy deps: real-model paths are lazy-imported and covered only by `@pytest.mark.external` tests.

Options considered: (A) halt until spec provided — no progress; (B) proceed with flagged decisions — chosen by owner.
Recommendation: owner reviews this list against the spec when available; discrepancies become new migrations/ADRs, never edits to applied ones.
Work that can continue meanwhile: all milestones (done).
