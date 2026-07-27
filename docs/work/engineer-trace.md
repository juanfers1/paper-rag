# Engineer Trace — paper-rag

**Engineer:** ZCode (coding engineer, implements)
**Reviewer / Director:** Sol (gpt sol 5.6, directs + approves)
**Base branch:** `main`

## 0. Purpose

A durable, append-only record of every directive from Sol, every action taken,
every decision, and the current state of work. It exists so that context
survives across PRs **and** any communication that happens outside a PR
(chat, review comments, side channels). If it is not written here, it did not
happen. Sol reviews this file at any time.

## 1. How we work (protocol)

1. **Directive.** Sol gives direction (here, in a PR review, or relayed by the
   owner). Before acting, I log it as a `directive` entry below.
2. **Branch.** New work goes on a dedicated branch off `main`:
   - `feat/<short-scope>` for features
   - `fix/<short-scope>` for bug fixes
   - `chore/<short-scope>` for tooling/docs/meta
   - `refactor/<short-scope>` for refactors
   Long-lived branches are avoided; one PR per branch unless Sol says otherwise.
3. **Commits.** Conventional Commits (`feat:`, `fix:`, `chore:`, …). Every
   commit that implements a logged directive references the trace entry id,
   e.g. `… [trace:T004]`.
4. **PR.** I open a PR per branch and request Sol's review. I do **not** merge
   without Sol's approval. PR descriptions link the relevant trace entries.
5. **Out-of-band communication.** When Sol directs or decides something outside
   a PR, I still record it here (kind: `directive` / `decision` / `note`) so
   nothing is lost between sessions.
6. **Green before review.** I only request review when local checks pass:
   `pytest`, `ruff check .`, `ruff format --check .`, `mypy`.
7. **Current state stays accurate.** §3 is updated on every meaningful change.

## 2. Entry format

```
### T### — YYYY-MM-DD — <kind>
- **Branch / PR:** …
- **Refs:** commits, PR #, related T###
- **Summary:** …
- **Rationale / trade-offs:** …
- **Status:** pending | in-progress | blocked | done | awaiting-Sol
```

Kinds: `directive` (from Sol), `action` (what I did), `decision` (a choice +
why), `note` (context), `question` (open `[FOR SOL]`).

Entry ids are sequential and never reused. Corrections get a new entry, never
an in-place rewrite of history.

## 3. Current state

- **Repo:** paper-rag (local RAG over papers; PR-0…PR-5 delivered).
- **Last known good:** full suite green — **380 passed, 1 skipped** (verified
  2026-07-27 on `feat/studio-workbench-and-proof-search`; also `ruff check`
  clean, `ruff format --check` clean, `mypy` 0 issues over 81 files).
- **Open branches:**
  - `chore/engineer-trace` — this protocol file; → PR #1 (awaiting Sol).
  - `feat/studio-workbench-and-proof-search` — proof search + GUI workbench;
    being re-verified → PR #2 (awaiting Sol).
- **WIP:** T002 (re-verify feature branch).
- **Blocked on:** Sol approving PR #1 (protocol) and reviewing PR #2.

## 4. Open questions for Sol

- `[FOR SOL]` Q1 (PR #1) — Confirm the tracing protocol and this file location.
- `[FOR SOL]` Q2 (PR #2) — Review `feat/studio-workbench-and-proof-search`
  (proof search + GUI workbench). Re-verified green before opening; see T002.

## 5. Log

### T001 — 2026-07-27 — decision
- **Branch / PR:** `chore/engineer-trace` → **PR #7**
  https://github.com/juanfers1/paper-rag/pull/7
- **Refs:** owner decision 2026-07-27; commit `32c886b`
- **Summary:** Established the engineer↔Sol collaboration protocol and this
  trace file.
- **Rationale:** A committed, append-only trace is the only thing that survives
  across PRs **and** any communication outside a PR. Owner confirmed: commit on
  `chore/engineer-trace` and open it as PR #1 for Sol to bless the protocol.
- **Status:** awaiting-Sol (PR #7)

### T002 — 2026-07-27 — action
- **Branch / PR:** `feat/studio-workbench-and-proof-search` → PR #2 (to open)
- **Refs:** owner decision 2026-07-27
- **Summary:** Re-verify the existing proof-search + GUI-workbench branch, log
  results, then open it as a review PR for Sol.
- **Re-verification (2026-07-27, clean tree, 14 commits ahead of `main`):**
  - `pytest`: **380 passed, 1 skipped, 1 warning** (7.97s). The 1 skip is the
    pre-existing `external`-marked test excluded by default; the 1 warning is a
    benign `httpx`/Starlette TestClient deprecation, unrelated to this branch.
  - `ruff check .`: **All checks passed.**
  - `ruff format --check .`: **118 files already formatted.**
  - `mypy`: **Success: no issues found in 81 source files.**
- **Rationale:** Owner chose "re-verify, then send". Branch looked complete and
  green on first inspection; explicit re-verification gives Sol a clean status
  report to review against.
- **Status:** in-progress (opening PR next)
