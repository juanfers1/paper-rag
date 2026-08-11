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
- **Last known good (platform-qualified, verified 2026-07-27 on PR #10,
  merged to `main` as `89134d7`):**
  - **CI / Linux (`ubuntu-latest`), ruff 0.16.0:** pytest **382 passed,
    0 skipped** (the `RLIMIT_AS` test runs on Linux); `ruff check .` clean;
    `ruff format --check .` clean (plain command, no `--preview`, 191 files);
    `mypy` clean over 81 source files.
  - **Local macOS (this engineer's host), ruff 0.15.22:** pytest **381 passed,
    1 skipped** (skip = `tests/test_lean_sandbox.py:316`, Linux-only);
    `ruff check .` clean; `ruff format --check .` clean; `mypy` 0 issues over
    81 files.
  - **Version-drift caveat (T007):** the two ruff versions disagree on Markdown
    Python-block formatting. Local plain `ruff format --check .` passing on
    0.15.22 does **not** prove CI (0.16.0) will pass. The reliable check is the
    CI run itself; do not claim green without a completed run whose head sha
    equals the PR tip.
- **Open branches:** intentionally not stored as a durable fact. Query live with
  `gh pr list --state open`; branch/PR state changes faster than this file.
- **Recently merged:**
  - `agent/s04-collection-isolation` → **PR #21** (merged `9850f5c`,
    2026-08-10) — collection-scoped retrieval and final egress isolation.
  - `fix/s07-isolated-request-connections` → **PR #19** (merged `9c72617`,
    2026-08-10) — request-scoped SQLite connections and project-scoped telemetry.
  - `agent/pypdf-security-update` → **PR #20** (merged `91399c2`,
    2026-08-10) — pypdf security upgrade, refreshed reproducible locks, and
    checkout-independent lock normalization.
  - `fix/s03-canonical-collection-scope` → **PR #18** (merged `5a7cc4a`,
    2026-08-07) — canonical collection scope.
  - `fix/s02b-corrective` → **PR #17** (merged `3020320`, 2026-08-01) —
    post-merge S02B trust-boundary corrections.
  - `fix/s02b-canonical-paths` → **PR #16** (merged `8de0641`, 2026-08-01) —
    canonical paths and storage ownership.
  - `chore/s02a-reproducible-dependencies` → **PR #15** (merged `6da2a6f`,
    2026-08-01) — reproducible dependency locks and advisory gates.
  - `fix/s01-emergency-containment` → **PR #14** (merged `cb55fe6`,
    2026-07-31) — emergency containment and honest defaults.
  - `chore/trace-roadmap-directive` → **PR #12** (merged `35e9dc5`,
    2026-07-27) — roadmap-directive trace bookkeeping (T016–T019). Two
    re-review cycles; both P1 contradictions closed before approval.
  - `agent/forensic-remediation-roadmap` → **PR #11** (merged `497c940`,
    2026-07-27) — the forensic remediation roadmap (25 cards, S01–S17).
  - `feat/chat-first-math-studio` → **PR #10** (merged `89134d7`,
    2026-07-27) — conversation-first math studio.
  - `chore/engineer-trace` → **PR #7** (merged `be4674a`, 2026-07-27) — this
    protocol file. First merge under the engineer↔Sol workflow; went through 4
    Sol reviews.
  - `fix/ci-ruff-format-pr0-plan` → **PR #8** (`7a4099e`, 2026-07-27) — CI unblock.
- **Latest completed directive:** S04 in T046–T049 is owner-merged as PR #21 after
  independent re-review and exact-head CI.
- **Current directive (authorized/in progress):** implement S05 only on top of the
  owner-merged PR #21 baseline; publish one ready PR after all local gates pass.
- **Release posture (per the merged roadmap, will be enforced by S01):**
  - **NO-GO for remote RAG generation** over the shared index; re-enable only
    after S03+S04+S07+S08+S09B+S10.
  - **NO-GO for host Lean execution**; re-enable only after S02B+S05+S06+S07.
  - **NO-GO for untrusted PDF ingestion**; re-enable only after
    S11+S12A+S12B.
  S04 is now on `main`, but remote RAG stays disabled until every remaining exit
  dependency passes and the capability is explicitly enabled.
- **Merge readiness policy (stands):** never store a "final" branch SHA in
  this file. For any future PR, check live: `gh pr view <n> --json
  headRefOid,mergeable,mergeStateStatus` for the tip + mergeability, and
  `gh pr checks <n>` for the required check on *that* tip. Only re-request
  review when the check is green on the current head, and only merge when
  approved + clean + mergeable (verified independently, not on word alone).
- **Already merged (for reference):** `feat/studio-workbench-and-proof-search`
  → **PR #6** (merged 2026-07-22, `c9a4a39`) — proof search + GUI workbench.
  No duplicate PR sent; the work is already in `main`. See T002.
- **Blocked on:** none recorded. Check live PR state before starting work.

## 4. Open questions for Sol

None. Q1 was resolved by Sol's approval and the merge of PR #7.

## 5. Log

### T001 — 2026-07-27 — decision
- **Branch / PR:** `chore/engineer-trace` → **PR #7**
  https://github.com/juanfers1/paper-rag/pull/7
- **Refs:** owner decision 2026-07-27; setup commit cited by message
  "chore(work): add engineer↔Sol trace protocol" (the oldest commit on this
  branch). **Not cited by SHA** — that commit's hash changes on every rebase
  (it has been `32c886b`, then `3b623b9`, then `b916a5a` over this PR's
  history), so any SHA stored here is stale by the next push. Per the policy
  adopted in T008, volatile commits are referenced by message + PR/trace ID,
  not by hash. See T007/T008/T010.
- **Summary:** Established the engineer↔Sol collaboration protocol and this
  trace file.
- **Rationale:** A committed, append-only trace is the only thing that survives
  across PRs **and** any communication outside a PR. Owner confirmed: commit on
  `chore/engineer-trace` and open it as PR #1 for Sol to bless the protocol.
- **Status:** awaiting-Sol (PR #7)

### T002 — 2026-07-27 — action
- **Branch / PR:** `feat/studio-workbench-and-proof-search` → **already merged
  as PR #6** (`c9a4a39`, 2026-07-22). No new PR opened.
- **Refs:** owner decision 2026-07-27 ("re-verify, then send"); PR #6
- **Summary:** Re-verified the existing proof-search + GUI-workbench branch,
  then discovered it was **already merged to `main`** as PR #6 (my local
  `origin/main` ref was stale at the start of the session). No duplicate PR was
  opened. Findings kept for the record:
- **Re-verification (2026-07-27, clean tree, 14 commits ahead of stale main):**
  - `pytest`: **380 passed, 1 skipped, 1 warning** (7.97s). The 1 skip is the
    pre-existing `external`-marked test excluded by default; the 1 warning is a
    benign `httpx`/Starlette TestClient deprecation, unrelated to this branch.
  - `ruff check .`: **All checks passed.**
  - `ruff format --check .`: **118 files already formatted.**
  - `mypy`: **Success: no issues found in 81 source files.**
- **Lesson:** `git fetch origin main` before any "is this merged?" decision;
  the stale local `origin/main` caused a near-miss duplicate PR.
- **Status:** done (no PR needed; merged work confirmed green)

### T003 — 2026-07-27 — directive
- **From:** Sol (relay via owner), PR #7 review
- **Decision:** PR #7 **NOT APPROVED**. Three findings:
  - **P1** — T001 references nonexistent commit `32c886b`; the actual setup
    commit is `3b623b9`.
  - **P2** — The initial "last known good" result is stale; CI reports 381
    passed, no skips.
  - **Merge blocker** — CI fails `ruff format --check .` because
    `docs/plans/pr0-plan.md` needs formatting. Outside the PR diff, but the
    required check is red.
- **Status:** in-progress (verifying each finding)

### T004 — 2026-07-27 — action
- **Branch / PR:** PR #7 (no new branch yet)
- **Summary:** Verified each of Sol's three findings independently before acting.
- **Findings:**
  - **P1 — CONFIRMED.** `git merge-base --is-ancestor 32c886b HEAD` → NO.
    `32c886b` was the pre-rebase setup commit; rebasing onto `origin/main`
    rewrote it to `3b623b9`, which *is* an ancestor of the PR tip. The trace's
    `Refs: … commit 32c886b` is dangling. Fix: correct the hash in T001.
  - **P2 — PARTIALLY CONFIRMED (platform artifact).** My local macOS run gives
    **380 passed, 1 skipped**; the skip is `tests/test_lean_sandbox.py:316`
    ("RLIMIT_AS enforcement is exact on Linux only"). CI runs on
    `ubuntu-latest` (.github/workflows/ci.yml:10) where that test runs and
    passes → **381 passed, 0 skipped**. Both counts are correct for their
    platforms; the trace stated one count as if universal. Fix: record the
    count as platform-qualified (macOS vs Linux/CI).
  - **P3 (merge blocker) — CONFIRMED, reproducible.** CI log
    (run 30276391954) shows `ruff format --check .` exits 1 on
    `docs/plans/pr0-plan.md`: aligned inline comments inside an embedded
    Python code block. **Root cause (CORRECTED in T007 — the diagnosis below
    was wrong):** I initially blamed "ruff preview mode." That is incorrect.
    The real cause is **unpinned version drift**: `pyproject.toml` pins
    `ruff>=0.5` with no upper bound, so CI's `pip install` pulled **ruff
    0.16.0** (latest), while my local venv had **0.15.22**. Ruff 0.16.0 changed
    its defaults so the *plain* `ruff format --check .` (no `--preview`) now
    formats Markdown Python blocks; 0.15.22 does not. So the same command gave
    different results on different versions — nothing to do with preview mode.
    The "preview" reproduction I cited was a red herring: `--preview` *also*
    reformats the file, but that is not what CI ran. My mistake was
    rationalizing a discrepancy I had not actually diagnosed. The file is
    **outside PR #7's diff** (pre-existing debt on `main`), but CI gates the
    PR, so it blocked.
- **Status:** awaiting decision on P3 scope (ask Sol)

### T005 — 2026-07-27 — action
- **Branch / PR:** `fix/ci-ruff-format-pr0-plan` → **PR #8 (MERGED)**
  https://github.com/juanfers1/paper-rag/pull/8 — merge `7a4099e`
- **Refs:** T004 P3; owner decision ("separate PR off main, then rebase");
  commit `e0f231d`
- **Summary:** Resolved the P3 merge blocker. Created `fix/ci-ruff-format-pr0-plan`
  off current `origin/main` (`c9a4a39`), applied
  `ruff format --preview docs/plans/pr0-plan.md` verbatim (no manual edits),
  opened PR #8. Diff is whitespace-only inside embedded Python code fences
  (aligned inline comments → single-space; blank lines between classes). No
  semantic change to spec text. CI green (4m10s). Merged by owner.
- **Status:** done

### T006 — 2026-07-27 — action
- **Branch / PR:** `chore/engineer-trace` → **PR #7**
  https://github.com/juanfers1/paper-rag/pull/7
- **Refs:** T005 (PR #8 merged); rebase onto `origin/main` `7a4099e`
- **Summary:** Rebased PR #7 onto post-#8 green `main`. **7 commits** (not 6 —
  I undercounted by not including this very trace-update commit), clean replay,
  no merge commits. At the time I recorded "all three findings closed," but
  Sol's re-review (T007) found three remaining errors in this very entry:
  - **Stale hash** — I wrote "hash corrected (`3b623b9`)" but the final rebase
    had already rewritten it to `b916a5a`.
  - **Stale CI run** — I cited run `30282208516` as "green," but that run was
    for head `9b12958`. The trace-correction commit I then pushed (`95168c3`)
    triggered a newer run `30282632053`, which had not yet finished when I
    claimed green. (It later passed; see T007.)
- **Lesson (process):** never claim CI green against a head that has *any*
  unpushed or just-pushed commits whose run hasn't completed. Always cite the
  run id **and** the head sha together, and confirm the run's head == the PR's
  current head.
- **Status:** superseded by T007

### T007 — 2026-07-27 — directive
- **From:** Sol, PR #7 re-review #2 (relay via owner)
- **Decision:** PR #7 **still NOT approved.** Three remaining findings (P1×2,
  P2). macOS/Linux explanation and PR #8 resolution accepted. **Do not merge
  until all three corrected and final-head CI passes.**
  - **P1a** — Final rebase rewrote `3b623b9`; current setup commit is `b916a5a`.
  - **P1b** — T006 says 6 commits; PR contains 7.
  - **P1c** — Green run `30282208516` tested prior head `9b12958`; current head
    `95168c3` has a newer CI run still in progress.
  - **P2** — Ruff diagnosis inaccurate. CI installed **ruff 0.16.0** and ran
    the **plain** command; local is **0.15.22**. Cause was **unpinned version
    drift**, not CI implicitly enabling preview mode.
- **Status:** in-progress (verifying + correcting)

### T008 — 2026-07-27 — action
- **Branch / PR:** `chore/engineer-trace` → **PR #7**
  https://github.com/juanfers1/paper-rag/pull/7
- **Refs:** Sol re-review #2 (T007)
- **Summary:** Verified each finding independently, then corrected the trace.
  All confirmed true:
  - **P1a — setup hash.** Current setup commit is `b916a5a` (the rebased
    `3b623b9`). This is the *third* hash this commit has had (`32c886b` →
    `3b623b9` → `b916a5a`). Corrected T001, and changed the policy: cite setup
    commits by message, not by a rebase-volatile hash.
  - **P1b — commit count.** `git rev-list --count origin/main..HEAD` == **7**.
    I undercounted as 6 because I recorded T006 before committing the trace
    update itself. Corrected T006 to 7.
  - **P1c — CI run/head mismatch.** Verified via `gh run view --json headSha`:
    run `30282208516` (the one I cited) has head `9b12958`; the current head
    `95168c3` triggered run `30282632053`, which had **not completed** when I
    claimed green. It has since completed: **pass (4m9s), head `95168c3`.** So
    the *final-head* CI requirement is now genuinely met, but my earlier claim
    was premature and against the wrong head.
  - **P2 — ruff root cause.** CI log shows `pip install` pulled **ruff 0.16.0**
    (latest, because `pyproject.toml` pins only `ruff>=0.5`); CI's command is
    the **plain** `ruff format --check .` (no `--preview`). Local is **0.15.22**.
    Ruff 0.16.0 changed defaults so plain formatting now covers Markdown Python
    blocks; 0.15.22 does not. My "preview mode" diagnosis was a fabrication to
    explain a discrepancy I hadn't actually investigated. Corrected T004 P3 and
    the §3 caveat.
- **Process changes adopted:**
  1. Do not cite rebase-volatile commit hashes as durable references; use the
     commit message + an ancestor check against the current tip.
  2. Do not claim CI green unless the cited run's head sha == the PR's current
     head sha and the run status is `completed/success`.
  3. Do not rationalize tool-version discrepancies by guessing modes; read the
     CI log for the installed version and the exact command first.
- **Status:** corrections committed; will verify final-head CI green on the
  corrected head before re-requesting Sol (T009)

### T009 — 2026-07-27 — action
- **Branch / PR:** `chore/engineer-trace` → **PR #7**
  https://github.com/juanfers1/paper-rag/pull/7
- **Refs:** T008; head `b71354c`
- **Summary:** Verified final-head CI the right way, then re-requested Sol.
  - New head after pushing T008 corrections: `b71354c`.
  - CI run `30283435800`: `status=completed`, `conclusion=success`,
    `headSha=b71354c...` (== PR tip). Watched to completion with
    `gh run watch --exit-status` rather than polling once.
  - Posted re-review #2 comment on PR #7
    (https://github.com/juanfers1/paper-rag/pull/7#issuecomment-5093823430).
- **Status:** awaiting-Sol (re-review #2)

### T010 — 2026-07-27 — directive
- **From:** Sol, PR #7 re-review #2 result (relay via owner)
- **Decision:** PR #7 **still NOT approved**, despite final-head CI being
  genuinely green (run `30283906233` on head `8916716` confirmed). Two
  trace-consistency issues remain:
  - **P1** — §3 called `b71354c` the final head, but the current head is
    `8916716`. Recording the new SHA in another commit would repeat the same
    self-reference. §3 should **defer merge readiness to the live PR check**,
    not store a "final" branch SHA.
  - **P2** — T001 still cites volatile hash `b916a5a`, contradicting the policy
    adopted in T008. Cite the commit message + PR/trace ID instead. Also: T001
    mistyped the original hash as `32c623b9`; it was `32c886b`.
  - After the wording fixes, **wait for CI on the new final tip without adding
    another tip-specific trace entry.**
- **Status:** in-progress (applying wording fixes)

### T011 — 2026-07-27 — action
- **Branch / PR:** `chore/engineer-trace` → **PR #7**
  https://github.com/juanfers1/paper-rag/pull/7
- **Refs:** Sol re-review #2 result (T010)
- **Summary:** Applied the two wording fixes. No new "final head" SHA stored
  anywhere — that was the core of Sol's P1.
  - **P1** — Rewrote §3 "WIP" and "Open branches" to defer merge readiness to
    the live PR check (`gh pr view 7 --json headRefOid` + `gh pr checks 7`),
    with an explicit note that storing a "final" SHA just creates a stale
    self-reference (this very entry's commit will move the tip again).
  - **P2** — T001 no longer cites any SHA for the setup commit. It now cites
    the commit *message* ("chore(work): add engineer↔Sol trace protocol") as
    the oldest commit on the branch, lists the historical hashes only as
    evidence of why SHAs are unreliable here, and fixes the typo
    (`32c623b9` → `32c886b`).
- **Status:** committed; will verify CI green on whatever the new tip is
  (without recording that tip as a "final" SHA anywhere).

### T012 — 2026-07-27 — directive
- **From:** Sol, PR #7 re-review #3 result (relay via owner)
- **Decision:** PR #7 **APPROVED for merge.** No remaining findings. Live CI
  passes on the current head; GitHub reports clean and mergeable; structural
  trace fixes are correct. Sol posted the clean review on the PR. GitHub
  cannot register a formal APPROVE (the authenticated account authored the
  PR), so the approval is recorded as a `COMMENTED` review with the text
  "Sol review: approved for merge" — engineer may merge.
- **Verification before merge (independent, not on word alone):**
  - `gh pr view 7 --json ...` → `state=OPEN`, `mergeable=MERGEABLE`,
    `mergeStateStatus=CLEAN`.
  - `gh pr checks 7` → `pass` on the current head.
  - Sol's re-review #3 (on the current head) → `COMMENTED`, body contains
    "approved for merge."
  All three agree with the relayed approval.
- **Status:** merging (T013)

### T013 — 2026-07-27 — action
- **Branch / PR:** `chore/engineer-trace` → **PR #7 (MERGED)**
  Merge commit `be4674a` on `main`, 2026-07-27.
- **Refs:** Sol approval (T012)
- **Summary:** First merge under the engineer↔Sol workflow. Verified
  mergeability independently (clean / mergeable / CI green on the final tip /
  approval review present) before issuing the merge — including re-verifying
  CI green on the tip that the pre-merge trace commit itself had just created.
  Sol reviewed four times (initial + 3 re-reviews); each cycle hardened the
  protocol — most notably the rule that mutable branch-tip state must not be
  encoded as durable trace facts.
- **Status:** done

### T014 — 2026-07-27 — directive
- **Branch / PR:** `chore/trace-post-merge-update` → **PR #9**
  https://github.com/juanfers1/paper-rag/pull/9
- **Refs:** owner directive after PR #10 merged; review findings on PR #9
- **Summary:** Repair PR #9 before merge. Its post-PR-7 bookkeeping still
  claimed that work was blocked on PR #7 approval, left Q1 open after that
  approval, and said the workflow awaited its first directive even though the
  chat-first work had subsequently completed in PR #10.
- **Decision:** Rebase PR #9 onto current `main`; update §3 with PR #10 and its
  verified checks; resolve the obsolete blocker and question; stop persisting
  open-branch state as prose and defer it to the live GitHub query.
- **Status:** done (implemented in T015)

### T015 — 2026-07-27 — action
- **Branch / PR:** `chore/trace-post-merge-update` → **PR #9**
  https://github.com/juanfers1/paper-rag/pull/9
- **Refs:** T014; PR #10 merge and successful CI run
- **Summary:** Rebased PR #9 onto current `main` and corrected every stale
  current-state claim identified in review:
  - §3 now records merged PR #10 and its verified Linux/local results.
  - Open-branch state defers to `gh pr list --state open` instead of freezing a
    fast-changing fact in the trace.
  - The obsolete PR #7 blocker is removed and Q1 is marked resolved.
  - The first post-protocol directive is recorded as completed by PR #10.
- **Local validation after rebase:** pytest **381 passed, 1 skipped**; ruff
  check clean; ruff format check clean (**118 files**); mypy clean over
  **81 source files**; targeted Markdown preview-format check clean for this
  trace (local ruff 0.15.22 compatibility check for CI's 0.16.0 behavior).
- **Status:** done locally; merge readiness remains the live PR #9 checks on
  whatever head is current after push, per §3 policy.

### T016 — 2026-07-27 — directive
- **From:** Sol, via owner (relay)
- **Refs:** PR #11 `agent/forensic-remediation-roadmap`
- **Summary:** Sol created the **forensic remediation roadmap** as PR #11 — a
  single-file plan (`docs/plans/forensic-remediation-roadmap.md`) dividing the
  July 2026 forensic audit remediation into **25 focused PR cards (S01–S17)**
  across six blocks (containment; data/proof boundaries;
  concurrency/providers/spend/consent; browser/ingestion; async chat/workflows;
  UI correctness/a11y/perf). Each card specifies scope, dependencies, required
  adversarial tests, objective merge gate, non-goals, and a copy-ready GLM
  prompt.
- **Decision / constraints from Sol:**
  1. PR #11's live review/merge state is **not stored here** (a stored head SHA
     goes stale and contradicts §3's no-volatile-SHA policy — see T018 P1[2]).
     Check live: `gh pr view 11` and `gh pr checks 11`.
  2. **S01 is authorized only after all three gates:** (a) PR #11 approved,
     (b) PR #11 **owner-merged**, and (c) an **explicit S01-only directive**
     received. The roadmap dependency is `plan merged`, not merely reviewed;
     one-card-at-a-time is an unnumbered program constraint, not roadmap rule 1.
  3. Roadmap rule #10: **GLM must not merge; Sol/Codex reviews and the owner
     merges.** (An owner can direct a merge, as happened for PR #11 in T018 —
     that is the owner exercising their own rule-10 authority, not GLM merging.)
- **Release posture (from the reviewed roadmap):** currently **NO-GO** for
  remote RAG generation over the shared index, for any model-generated Lean on
  the host, **and for untrusted PDF ingestion**. A public collection selection
  can retrieve private text today. Re-enable gates: remote RAG after
  S03+S04+S07+S08+S09B+S10; Lean after S02B+S05+S06+S07; PDF ingestion after
  S11+S12A+S12B. S01 also disables untrusted PDF ingestion.
- **Status:** superseded by T018 (PR #11 merged by owner).

### T017 — 2026-07-27 — action
- **Branch / PR:** `chore/trace-roadmap-directive` (this entry)
- **Refs:** T016; PR #11
- **Summary:** Before logging the directive, I read the full roadmap and
  independently verified the factual premises its authority rests on (this is
  sanity-checking the plan I will implement from, not starting S01):
  - **Cited ADRs exist:** 001, 011, 033, 036, 037, 039, 040 — all present in
    `docs/adr/`.
  - **KaTeX CDN claim (S11, ADR-036 violation) — CONFIRMED.** `base.html`
    loads 3 resources from `cdn.jsdelivr.net/npm/katex@...` (CSS + JS + auto-
    render). ADR-036/runbook promise offline/local assets. Real violation.
  - **Dependency-drift claim (S02A, ADR-011) — CONFIRMED.** Every dev dep is
    an open `>=` lower bound (`ruff>=0.5`, `mypy>=1.11`, …); **no lock file**
    is tracked. This is the exact drift that made CI pull ruff 0.16.0 vs my
    local 0.15.22 during PR #7.
  - **Shared-SQLite-connection claim (S07) — CONFIRMED.** `_build_deps`
    creates one `Database(db_path, check_same_thread=False)`; `database.connect()`
    is called across browse/formalize/ask handler paths sharing that object.
  - Roadmap reserves 11 ADRs (041–051) and 7 migrations (0007–0013); applied
    migrations 0001–0006 stay byte-identical.
- **Conclusion:** the roadmap's premises are sound on the points I can verify
  from the codebase. No factual objections to flag before the owner merges
  PR #11. I have not started S01. **S01 requires all three gates** (PR #11
  approved — done; owner-merged — done; explicit S01-only directive — not
  yet issued); see T016/T018. Until the third gate is received, S01 stays
  unauthorized.
- **Status:** done (verification recorded)

### T018 — 2026-07-27 — directive + action
- **From:** owner, via relay; Sol review on PR #12
- **Refs:** PR #11 merge; PR #12 corrections (T016/T017 wording)
- **Events:**
  1. **Owner directed merge of PR #11.** I verified independently before
     acting and found PR #11 was **already merged by the owner** (merge
     commit `497c940` on `main`; the branch had advanced beforehand with a
     "close roadmap security review gaps" commit). My merge action was
     therefore moot — the owner exercised their rule-10 authority directly.
     Roadmap file is now on `main`
     (`docs/plans/forensic-remediation-roadmap.md`). Live branch/check state
     for PR #11 is **not stored here** — query `gh pr view 11` /
     `gh pr checks 11`.
  2. **Sol posted five required corrections on PR #12** (the trace-only
     bookkeeping). All are trace-wording fixes; I applied each to T016/T017
     and §3:
     - **P1[1]** — "after approval" → require all **three gates** (approved +
       owner-merged + explicit S01-only directive) before S01. Roadmap
       dependency is `plan merged`, not merely reviewed.
     - **P1[2]** — removed any stored PR #11 branch-head SHA and CI snapshot.
       They contradict §3's no-volatile-SHA policy and go stale. T016 points
       to `gh pr view 11` / `gh pr checks 11` for live state.
     - **P1[3]** — updated release posture: S01 also disables untrusted PDF
       ingestion; remote RAG gates through S03+S04+S07+S08+S09B+S10; Lean
       through S02B+S05+S06+S07; PDF through S11+S12A+S12B.
     - **P2[4]** — fixed rule/role wording: one-card-at-a-time is an
       **unnumbered program constraint**, not roadmap rule 1; rule 10 is
       "Sol/Codex reviews and the owner merges" (not "owner/Sol merge").
     - **P2[5]** — removed the volatile "~1267 lines" line-count detail from
       T016; no durable trace value and it drifts.
- **Status:** corrections applied; PR #12 rebased onto merged `main`; will
  verify final-head CI before re-requesting Sol. **S01 remains unauthorized**
  — gate (c), the explicit S01-only directive, has not been issued.

### T019 — 2026-07-27 — action
- **Branch / PR:** `chore/trace-roadmap-directive` → **PR #12 (MERGED)**
  Merge commit `35e9dc5` on `main`.
- **Refs:** Sol re-review #2 approval; owner merge per roadmap rule #10
- **Summary:** PR #12 (trace-only roadmap-directive bookkeeping) approved by
  Sol after two re-review cycles, then **merged by the owner** — not by GLM,
  per rule #10. Before recording the approval, I verified independently:
  Sol's approval comment present ("APPROVED FOR OWNER MERGE — no findings"),
  PR state `MERGED`, and `main` advanced. My merge action was moot; the owner
  exercised rule-10 authority directly, as with PR #11.
- **S01 gate status after this merge:**
  - (a) PR #11 approved — done
  - (b) PR #11 owner-merged — done (`497c940`)
  - (c) explicit S01-only directive — **NOT yet issued at this point**
  (status accurate as of T019; gate (c) was subsequently issued — see T020.)
- **Status:** done (superseded re: gate (c) by T020)

### T020 — 2026-07-27 — directive
- **From:** Sol/Codex, on PR #13 (relay via owner)
- **Refs:** PR #13 review comment; this entry
- **Summary:** **Gate (c) ISSUED — S01 is authorized.** Sol/Codex reviewed
  PR #13 (the post-merge bookkeeping) and posted the **explicit S01-only
  directive** unconditionally, while also noting that a *conditional* explicit
  S01-only directive had already been present in the PR #12 approval comment
  and became active when the owner merged PR #12. Either way, gate (c) is
  satisfied.
- **Decision (verbatim scope, from Sol):**
  Implement **only S01 — Emergency containment and honest defaults** from
  `docs/plans/forensic-remediation-roadmap.md`. Begin after corrected PR #13
  is owner-merged: branch from latest green `main`, then:
  1. Reproduce the S01 defects with deterministic failing tests first.
  2. Add fail-closed gates proving: zero remote-provider sends for every
     unscoped remote-RAG request; zero real Lean process launches while
     confined execution is disabled/unavailable; zero request-body bytes
     read and zero parser launches for untrusted PDF ingestion while gated.
  3. Preserve bounded fakes and unaffected local-only paths.
  4. Make local/remote-processing UI language truthful.
  5. Document the exact remote-RAG, Lean, and PDF exit conditions; lift none
     in S01.
  6. Add required security/concurrency CI sentinels and run all global
     roadmap checks.
  7. Do not implement S02 or later-card work. One ready S01 PR for Sol/Codex
     review. **GLM must not merge.**
- **Authorization status:** no further S01 authorization is required after
  corrected PR #13 is owner-merged. Remote RAG, host Lean, and untrusted PDF
  ingestion remain **NO-GO** until their roadmap exit chains pass.
- **Status:** directive received; PR #13 wording corrected (T021); S01
  implementation begins after PR #13 merge.

### T021 — 2026-07-27 — action
- **Branch / PR:** `chore/trace-pr12-merged` → **PR #13**
- **Refs:** T020 (gate (c) directive); PR #13 review
- **Summary:** Applied the P1 correction Sol required on PR #13: removed the
  stale "gate (c) not yet issued / S01 unauthorized" wording and replaced it
  with the authorized state. Touched:
  - **§3** — "Next directive" now reads S01 **authorized**, all three gates
    done, begin after PR #13 merge, no further authorization.
  - **T019** — kept its historical accuracy (gate (c) was indeed not yet
    issued at that moment) but added a one-line forward-pointer to T020 and
    marked its status superseded re: gate (c). Did not rewrite history.
  - **T020** (new) — the authoritative record of gate (c) issued + the full
    verbatim S01 scope.
  - **PR #13 body** — rewritten to the authorized state (see push).
- **Rule honored:** no branch-head SHA stored. Live PR #13 state via
  `gh pr view 13` / `gh pr checks 13`.
- **Status:** corrections committed; will verify CI on the new live tip, then
  await owner merge. **Do not start S01 until PR #13 is owner-merged** (Sol's
  directive gated implementation on the corrected PR #13 merging first).

### T022 — 2026-07-27 — action
- **Branch / PR:** `fix/s01-emergency-containment`
- **Refs:** S01 directive (T020); PR #13 owner-merged (`bd865b2`)
- **Summary:** PR #13 merged (`bd865b2`, 2026-07-27T22:02Z); owner relayed that
  GLM should branch from latest green `main` and implement S01 only, with no
  further bookkeeping PR. Verified `main` tip green (CI `completed/success` on
  `bd865b2`), branched `fix/s01-emergency-containment`. Local baseline before
  any S01 change: pytest **381 passed, 1 skipped**; ruff/format/mypy clean.
- **Trust-boundary map** (via exploration; entry points + seams for the gates):
  - **A. Remote RAG** — `core/ask.py:140` `ask()` is the chokepoint; both
    fusion (`ask.py:176`) and baseline (`ask.py:224`) call
    `generate_with_policy` → `providers/registry.py:233` `client.generate`.
    No `CollectionScope` exists today (S03 adds it) → scope unproven for every
    collection. Test seam: `provider_factory`/`providers` injects a fake
    `ProviderRegistry`.
  - **B. Real Lean** — `gui/deps.py:180` `lean_compiler()` and `cli.py:814`
    `_lean_compiler()` are the only `SubprocessLeanCompiler` construction sites
    (host fork/exec at `sandbox.py:331`). De-facto toggle today is
    `FormalizationConfig.lean_project_dir`. Test seams: `FakeLeanCompiler`
    (`sandbox.py:249`) and `runner=` injection (`sandbox.py:296`).
  - **C. Untrusted PDF** — GUI upload at `gui/views/browse.py:141` (body read)
    → `ingest_pdf` (`core/ingest.py:30`); CLI `_add_one` (`cli.py:338`).
    No ingestion-enable flag today. Must gate before any body buffering.
- **Status:** mapped; per-card plan next (T023).

### T023 — 2026-07-27 — action
- **Branch / PR:** `fix/s01-emergency-containment`
- **Refs:** T022; roadmap rule #14 (per-card plan before code)
- **Summary:** Wrote `docs/plans/hardening-s01-emergency-containment.md`
  following the entry-gate → objective → boundaries → design → tests → CI →
  exit-conditions → non-goals → milestones → compatibility pattern. Design:
  new `CapabilitiesConfig` with `Literal[False]` defaults for the three
  dangerous capabilities (matching the `network_disabled`/`refuse_if_toolchain_absent`
  pattern — enabled is un-validatable in prod YAML, only reachable via test
  fixtures); `domain/capabilities.py` gate functions; `CapabilityDisabled`
  domain error rendered by the existing GUI exception handler.
- **Status:** plan written; failing tests next (M1, roadmap rule #2).

### T024 — 2026-07-27 — action
- **Branch / PR:** `fix/s01-emergency-containment`
- **Refs:** T023; S01 milestones M1–M5
- **Summary:** Implemented the three fail-closed containment gates and truthful UI.
  **Design change from T023:** capabilities are `bool = False` defaults, **not**
  `Literal[False]`. `Literal[False]` blocked the deterministic test harness from
  enabling them (the CLI integration tests load config from a path the harness
  controls, which can't use `model_construct`). `bool = False` preserves the
  fail-closed production posture (production `config.yaml` doesn't set them)
  while letting tests opt in. The safety property is "default off + no
  production YAML sets them," not "YAML-unvalidatable."
- **What landed (milestones M1–M5):**
  - **Config:** `CapabilitiesConfig` (`remote_rag_generation`, `real_lean_execution`,
    `untrusted_pdf_ingestion`, all default `False`) on `AppConfig`.
  - **Gates:** `domain/capabilities.py` — `assert_remote_rag_allowed` (called at
    the top of `ask()`), `assert_real_lean_allowed` (in `gui/deps.lean_compiler()`
    and `cli._lean_compiler()`, before the project-dir check), `assert_pdf_ingestion_allowed`
    (in the upload route before `file.file.read()` and in `cli._add_one` before
    `ingest_pdf`). New `CapabilityDisabled` error.
  - **Tests:** `tests/test_s01_containment.py` (11 tests, marked
    `security_regression`) — spies record zero calls/bytes; fakes/local paths
    preserved via `tests/_capabilities.py::enable_all_capabilities` and a
    `capabilities:` block in the CLI test YAML.
  - **Truthful UI:** `gui/app.py` exposes `gui_remote_egress_possible` (true if
    any ask-chain model's provider `requires_api_key`); `base.html` sidebar shows
    "May send excerpts to a remote model" instead of "Private to this machine"
    when remote egress exists.
  - **CI groups:** `.github/workflows/ci.yml` adds `security-regressions` and
    `concurrency` named steps; `pyproject.toml` registers the markers; two
    sentinels (`test_ci_group_sentinel.py`, `test_concurrency_sentinel.py`) guard
    the wiring so a group can never silently run zero tests.
- **Global checks (M6):** pytest **395 passed, 1 skipped**; ruff check clean;
  ruff format clean (123 files); mypy clean (82 source files).
- **Status:** implementation complete; opening S01 PR next (T025).

### T025 — 2026-07-27 — action
- **Branch / PR:** `fix/s01-emergency-containment` → S01 PR (to open)
- **Refs:** T024; roadmap rule #10 (GLM must not merge)
- **Summary:** Opening the S01 PR for Sol/Codex review. Used the roadmap's
  review-handoff template (defect reproduced / root cause / change / non-goals /
  compatibility / evidence / remaining risk). No gate is lifted; remote RAG,
  real Lean, and untrusted PDF ingestion remain NO-GO until their exit chains
  pass. GLM does not merge; owner merges after Sol approval.
- **Status:** in-progress (PR open, awaiting Sol review)

### T026 — 2026-08-01 — directive
- **From:** Sol/Codex, PR #14 review (relay via owner)
- **Refs:** PR #14 at head `c45d594`; review posted on GitHub
- **Decision:** PR #14 **NOT APPROVED.** CI green but the S01 security merge
  gate is not genuinely satisfied. Six findings (5×P1, 1×P2), all sharing one
  root error: **I gated/tested helper functions, not real trust boundaries.**
  1. **[P1] PDF gate runs after the body is consumed.** FastAPI's multipart
     parser + `CsrfMiddleware` (reads/joins the whole POST body at
     `gui/app.py:333-346`) buffer the upload *before* `upload_paper` can call
     the gate. Test calls the helper directly + an unrelated mock. Must refuse
     at an ASGI boundary before the first `receive()`, tested with a real
     ASGI receive/body-byte spy + parser spy + CLI `_add_one` `ingest_pdf` spy.
  2. **[P1] RAG gate incomplete + overbroad.** Socratic proof guidance still
     loads context + calls `generate_with_policy` (`socratic/engine.py:397-466`)
     → ungated remote send. Meanwhile `ask()` is refused before routing/fusion-
     abstention, blocking genuinely local providers. Gate every remote send at
     the transport chokepoint with a fail-closed locality classification; keep
     local inference + no-send abstentions working.
  3. **[P1] Tests are false positives.** `_SpyProvider` never put in `AskDeps`
     (a different MagicMock is); Lean test calls the helper not `lean_compiler`
     with a process-construction spy; PDF tests call only the helper; fusion
     test checks only that *some* error occurs. They stay green if gates are
     removed from real entry points. Rebuild as end-to-end boundary tests on
     real fake transport / compiler+Popen / ASGI receive / parser; cover
     private/default/project/public.
  4. **[P1] Production YAML can re-enable the gates.** `bool` fields let an
     operator set `true` before exit chains pass — contradicts the merged plan's
     `Literal[False]` + "no intermediate card may lift a production gate." Also
     makes `domain/capabilities.py` comments factually wrong. Restore
     `Literal[False]`; tests bypass via DI/test-construction, not prod config.
  5. **[P1] UI falsely claims "Private to this machine."** `requires_api_key`
     ≠ network locality (a keyless HTTPS provider reads as local); only the
     `ask` task is checked, ignoring `proof_guidance`. Use fail-closed locality
     (verified loopback-only = local) over every excerpt-sending task; add
     keyless-remote-URL + remote-non-ask tests.
  6. **[P2] CI sentinels prove nothing.** They check marker registration, run
     in the unconditional full-suite step, and stay green if the named workflow
     steps are deleted. Add a workflow contract/CI handshake that fails unless
     each required named group actually executes.
- **Standing instruction:** keep to S01 only; add deterministic failing
  reproductions for the boundary defects first, then request re-review on the
  new live head. Do not merge until re-approved.
- **Status:** in-progress (planning the rework — see T027)

### T028 — 2026-07-31 — action
- **Branch / PR:** `fix/s01-emergency-containment` → **PR #14**
- **Refs:** Sol's PR #14 design review (six amendments); T026; commit `d13778f`
- **Summary:** S01 rework v2 implemented (design-review amendments applied).
- **Trigger:** Sol's second PR #14 comment ("design review of the S01 rework
  plan") — the rework direction was accepted but six amendments were required
  before implementation. Live head at the time of this work: `c45d5942`, PR OPEN,
  `reviewDecision` empty. The prior "not approved / do not merge" stands.
- **Starting state:** the working tree held M1 scaffolding only — capability
  fields already restored to `Literal[False]`, `tests/_capabilities.py` deleted,
  `tests/test_s01_containment.py` reduced to a marker stub, and the per-route
  gates removed from `core/ask.py` and `gui/views/browse.py` **without** their
  replacements landed. Between those two states the tree was strictly *less*
  contained than `c45d5942`; this change closes that window.
- **Implemented:**
  - `domain/locality.py` — single fail-closed classifier (`urlsplit` +
    `ipaddress.is_loopback`, exact `localhost`; rejects missing/malformed URLs,
    malformed ports, credentials in the authority, non-HTTP(S) schemes,
    non-loopback names, IPv4-mapped IPv6). Verified against 27 adversarial cases.
  - `providers/contained.py` — `ContainedProvider` refusing every non-loopback
    `.generate()` before touching the inner transport, with frozen gate state;
    `build_hardened_http_client()` disabling redirects and env proxies.
  - `providers/registry.py` — wraps each raw client exactly once in
    `build_provider_clients`, passing the hardened HTTP client into both SDK
    constructors. No second wrap in `gui/views/formalize.py`.
  - `gui/containment.py` — outermost ASGI `PdfContainmentMiddleware` refusing
    before the first `receive()` and emitting its own 403 (HTMX-aware), so it
    cannot degrade into a 500 above the exception-handler layer.
  - `gui/app.py` + `templates/base.html` — egress language computed with the
    shared classifier across `ask`/`proof_guidance`/`formalization`; states the
    "all non-loopback sends blocked" posture.
  - `tests/test_s01_containment.py` — rebuilt: spies inside the wrapper, raw ASGI
    receive spy outside the whole app, CLI parser spy, Lean construction +
    `Popen`/`run` spies, collection-visibility sweep, UI adversarial cases.
  - `tests/test_ci_workflow_contract.py` (new, unmarked) + reworked runtime
    sentinels; `ci.yml` named steps now export distinct `PAPERRAG_CI_GROUP` values.
  - `tests/test_architecture_invariants.py` — raw constructors confined to the
    seam; `ContainedProvider` construction pinned by AST check.
- **Verification status:** NOT yet run. The sandbox used for this work has
  Python 3.10 only (the project requires 3.12) and no egress to GitHub, so
  pytest/mypy/ruff/format have not been executed and CI has not been checked
  against the live tip. The locality classifier was exercised standalone under
  3.10 (27/27 cases correct); everything else is unverified.
- **Not done (deliberately):** no S02+ work, no merge, no approval claimed. Sol
  must re-review the new live head.
- **Status:** superseded re: verification by **T029** — the "NOT yet run" note
  above was accurate when written and is no longer current. History not
  rewritten (§2 policy); T029 carries the corrected record.

### T029 — 2026-07-31 — action
- **Branch / PR:** `fix/s01-emergency-containment` → **PR #14**
- **Refs:** T028; commit `d13778f` (implementation) and this trace commit
- **Summary:** Ran the full local gate on the owner's macOS host (Python 3.12,
  the platform the project actually targets) and fixed the three real defects it
  surfaced. T028's "verification pending" status is now closed.
- **Verification (local macOS, after fixes):**
  - `pytest` — **452 passed, 3 skipped**
  - `pytest -m "security_regression"` — **61 passed, 1 skipped**
  - `mypy` — clean over **85 source files**
  - `ruff check .` — clean; `ruff format --check .` — clean (**126 files**)
  - CI against the live PR tip: **not yet checked** — the new head must be pushed
    first, and per §3 policy green is only claimed when a *completed* run's head
    sha equals the PR tip.
- **Defects the run caught (all mine, all now fixed):**
  1. **IPv4-mapped IPv6 misclassified as local.** `is_loopback_url(
     "http://[::ffff:127.0.0.1]/v1")` returned `True` on 3.12.13 but `False` on
     the 3.10 sandbox where I first checked it. CPython changed
     `IPv6Address.is_loopback` to follow `ipv4_mapped` in recent 3.12 patch
     releases. A security classifier whose verdict depends on the interpreter
     patch version is a defect whichever answer you prefer, so `locality.py`
     now rejects IPv4-mapped IPv6 **explicitly** rather than delegating.
     Deterministic and fail-closed. *Lesson: mirrors T004/T008 — do not verify a
     version-sensitive behaviour on a different runtime than the target and call
     it verified.*
  2. **Proof-search containment test asserted the wrong observable.**
     `ProofSearchEngine.search` catches provider failures per depth and logs
     them rather than propagating, so `pytest.raises` was testing the engine's
     error handling, not containment. The test now asserts the inner spy stayed
     at zero calls, no proof was verified, **and** that the containment refusal
     is what stopped it — so an unrelated failure masking the gate fails the test
     instead of passing it.
  3. **`test_provider_contract.py` reached a now-wrapped transport.**
     `clients["local"]._client` → `clients["local"].inner._client`, since
     `build_provider_clients` returns `ContainedProvider` wrappers.
- **GUI upload tests (`test_gui_app.py`).** These two passed at `c45d5942` only
  because they enabled `untrusted_pdf_ingestion` through
  `tests/_capabilities.py` — precisely the validated-config bypass Sol's P1 #4
  bans. That file is gone, so they now meet the ASGI refusal. They cover the
  upload route's own logic (suffix check, ingestion, redirect), which S01 does
  not change, so they run below the containment layer via a test-side helper
  `_app_without_pdf_containment` that strips the middleware from an
  already-built app. Deliberately **not** a `create_app` kwarg: that would be
  the same defect relocated from YAML into a function signature. The
  fully-wired app's 403 refusal is asserted in `tests/test_s01_containment.py`.
  The helper's docstring says to delete it when S11+S12A+S12B lift the gate.
- **Environment note (not a code defect):** the first full-suite run produced 79
  cascading errors — `sqlite3: unable to open database file`,
  `OSError: [Errno 24] Too many open files`. Cause is macOS's default
  `ulimit -n 256` against chromadb's per-`tmp_path` handle usage. Clean at
  `ulimit -n 4096`. Recorded because it will recur on any fresh macOS checkout
  and looks alarming; CI (`ubuntu-latest`) is unaffected.
- **[FOR SOL] Two judgment calls I'd flag for review**, since on both a
  reasonable reviewer could take the other side:
  1. `_app_without_pdf_containment` — a test-side bypass replacing a banned
     config bypass. The smaller alternative is to rewrite those two tests to
     simply assert the 403 and drop the route-logic coverage until the gate
     lifts.
  2. Rejecting IPv4-mapped IPv6 — `::ffff:127.0.0.1` genuinely *is* loopback,
     so this errs strict. I chose cross-version determinism over literal
     accuracy.
- **Status:** local gate green; awaiting push, live-tip CI confirmation, then
  Sol re-review. Not merged; no approval claimed.

### T030 — 2026-07-31 — directive + action
- **From:** Sol/Codex, PR #14 re-review on head `907a9f7` (relay via owner)
- **Refs:** T028/T029; CI green on `907a9f7` (5m08s, after an initial
  "no checks reported" timing race)
- **Decision:** **still NOT APPROVED.** Production design accepted as materially
  improved — single wrap seam, `.generate()` refusal, shared fail-closed
  locality, redirect/proxy hardening, PDF refusal outside CSRF/multipart owning
  its response, `Literal[False]` capabilities, coherent CI contract. But the
  **security evidence did not exercise the paths it claimed to cover.** Four
  findings (3×P1, 1×P2):
  1. **[P1] The collection sweep was a false parameterization.**
     `test_registry_transport_refuses_for_every_collection_visibility` took
     `collection` and never passed it anywhere — all four cases ran an identical
     bare `registry.generate()`. Its docstring claimed coverage of baseline ask,
     fusion, Socratic and formalization; none of those functions was invoked
     anywhere in the module. Required: real baseline `ask()` per visibility, real
     fusion admitting **and** abstaining, a real Socratic hint, and a
     verified-loopback provider through those same consumers.
  2. **[P1] The CLI Lean construction site was untested.** Only
     `GuiDeps.lean_compiler()` was covered; `cli._lean_compiler()` is the second
     production site and both were required.
  3. **[P1] The sidebar could still make a false global locality claim.**
     `EXCERPT_SENDING_TASKS` named three tasks while `segmentation` and
     `technique_cards` also route to providers, yet the rendered fallback
     asserted *every* configured endpoint was loopback.
  4. **[P2] The upload CSRF regression passed for the wrong reason.** It used the
     fully contained app, so the outer PDF middleware answered 403 before CSRF
     ran — green even with upload CSRF validation deleted. Also: the middleware's
     comment called the request "authenticated", which it cannot know.
- **Implemented:**
  - Deleted the bare-registry sweep. Added real-consumer tests:
    `test_baseline_ask_refuses_remote_transport_for_every_collection`
    (default/private/project/public, collection wired into `AskDeps` and thus
    `PolicyEngine.decide`), `test_fusion_ask_refuses_remote_transport_when_the_gate_admits`,
    `test_fusion_abstention_still_works_and_sends_nothing`,
    `test_socratic_hint_refuses_remote_transport`, and
    `test_loopback_provider_reaches_transport_through_baseline_ask` as the
    positive control through the same consumer.
  - **Two structural guards against re-committing this defect class.** The test
    collections are declared with no model/retention restrictions, because an
    unknown or restricted collection is refused by policy *before* the transport
    and would zero the spy for the wrong reason. And every path routes its
    exception through `_assert_containment_refused`, which fails unless the
    message is the containment refusal.
  - `test_cli_lean_compiler_refuses_before_constructing_a_subprocess_compiler`,
    with `lean_project_dir` set so the refusal cannot be `LeanProjectNotConfigured`.
  - Root-caused the UI finding instead of extending the list: `EXCERPT_SENDING_TASKS`
    is **deleted** and the label is derived from every configured task chain. A
    hand-maintained allowlist drifts whenever a task is added — which is exactly
    how `segmentation`/`technique_cards` went missing. Two tests: the adversarial
    local-conversational/remote-segmentation config, and one pinning that the
    considered set equals all routable chains.
  - CSRF test moved to `_app_without_pdf_containment` and now asserts the refusal
    is the CSRF one (`"CSRF" in text`, `"containment-disabled" not in text`).
    Middleware comment corrected to state it runs above CSRF and before any body
    read, and makes no authentication claim.
- **Defects my own guard caught during this cycle** (all fixed):
  1. `_StaticStore` lacked `list_papers`, which `_fusion_context` needs.
  2. `min_signals=2` is **un-constructible** — config validation rejects a value
     above the configured signal count, so that lever cannot express abstention
     at all. Abstention now uses `min_fused_score=0.9` against the ~0.0164 a
     single rank-1 RRF signal scores at `k=60`.
  3. The Socratic path validates the registry's `prompt_version` against
     `SocraticDeps.prompt_version` before generating. Mine defaulted to `"v1"`
     against `"hint_v1"`, so the test aborted **before** the transport — meaning
     `spy.calls == []` was trivially true. Under the previous pattern this would
     have gone green as a Socratic containment test that never exercised
     containment. `_assert_containment_refused` converted it into a failure
     naming the real cause. The guard worked on precisely the defect class it
     was written for.
- **Verification (local macOS, Python 3.12):** `pytest` **458 passed, 3 skipped**;
  `pytest -m "security_regression"` **67 passed, 1 skipped**; `mypy` clean over
  **85 source files**; `ruff check .` and `ruff format --check .` clean.
  Live-tip CI still to be confirmed on the pushed head before re-review.
- **Status:** local gate green; awaiting push, live-tip CI, then Sol re-review.
  Not merged; no approval claimed.

### T031 — 2026-08-01 — directive
- **From:** owner (relay), after PR #14 merge
- **Branch / PR:** `chore/s02a-reproducible-dependencies` off `main` `cb55fe6`
- **Refs:** roadmap card S02A; ADR-001; ADR-011; T004/T007/T008 (the observed
  drift incident this card removes); T030 (S01 evidence corrections)
- **Entry gate verified independently, not on word alone (§3 policy):**
  `git fetch origin --prune` then `gh pr view 14` → `state=MERGED`,
  `mergedAt=2026-08-01T02:18:36Z`, `mergeCommit=cb55fe6`,
  `headRefOid=97a95bb` (matches T030's commit). `origin/main` advanced
  `bd865b2..cb55fe6`. Before fetching, the local `origin/main` still read
  `bd865b2` and I declined to branch on it — T002 records the near-miss duplicate
  PR that a stale `origin/main` caused previously.
- **Roadmap check:** S02A's `Depends on` is "plan merged" only; S01 and S02B are
  listed as *parallel-capable*, not prerequisites. The owner's directive
  nonetheless gated S02A on PR #14 merging, which is now satisfied, so the
  stricter of the two conditions holds and no parallel-branch reasoning is needed.
- **Scope (verbatim constraints):** implement **S02A only**. Plan doc before code.
  Reproduce drift with deterministic failing tests first. ADR-041 selecting the
  lock mechanism while preserving pip/setuptools and the no-uv decision unless
  explicitly superseded with owner-reviewed rationale. One exact frozen dependency
  graph with hashes where supported. Local bootstrap and CI use the same frozen
  install. Explicit lock-check and frozen-install commands in CI. Pin Ruff, mypy,
  pytest and other dev tooling. Dependency advisory scanning. SBOM from the frozen
  environment. Machine-readable advisory exceptions requiring exact advisory ID,
  rationale, embedded-only invariant, owner and expiry. CVE-2026-45829 conditional
  only while Chroma `PersistentClient` is the sole reachable mode. Architecture
  test prohibiting Chroma server/API startup or imports. Test that changed
  dependency declarations invalidate the lock. Test expired, wildcard, ownerless
  and rationale-free exceptions. Run `pip check`, advisory scanning, full pytest,
  mypy, ruff and formatting. **Do not** inspect or expose the owner's real `.env`,
  secrets or corpus. **Do not** change paths, permissions, runtime features, or
  implement S02B+. One ready PR only after CI succeeds on its live head. Do not
  merge; Sol reviews and the owner merges.
- **M1 delivered:** `docs/plans/hardening-s02a-reproducible-dependencies.md` and
  `docs/adr/ADR-041-dependency-locking.md`. ADR-041 **confirms** ADR-001 rather
  than superseding it (setuptools, pyproject, pip install path, uv/poetry still
  rejected) and answers ADR-001's "one fewer tool" rationale directly: pip-tools
  is required only to *regenerate* the lock, while every install site uses stock
  `pip --require-hashes`, so the tool count at install time is unchanged.
- **`[FOR SOL]` open question — platform scope of the lock.** `--generate-hashes`
  resolves per interpreter/platform, and this project ships platform-specific
  wheels (chromadb, torch via sentence-transformers) with already-documented
  macOS/Linux divergence. The plan plus ADR-041 propose **two locks generated from
  the same declarations** (`requirements/linux-py312.txt` authoritative for CI,
  `requirements/macos-py312.txt` for local bootstrap), with the lock check
  validating both, so declarations stay single-sourced. The stricter alternative
  is one Linux-only lock with local development inside a container, which would
  conflict with ADR-001's documented `python -m venv` bootstrap. Owner/Sol
  decision requested before M3.
- **Verification constraint (recorded up front):** `pip-compile` needs Python 3.12
  with PyPI access; this engineer's sandbox has 3.10 only, so lock generation must
  run on the owner's host or in CI. Per T029/T030 — two cycles where asserting
  unexecuted behaviour produced defects — no claim that the lock resolves or
  installs will be made from inspection alone.
- **Status:** M1 complete (plan + ADR); M2 (failing drift tests) next.

### T032 — 2026-08-01 — action
- **From:** engineer, continuing T031 (S02A)
- **Branch:** `chore/s02a-reproducible-dependencies`
- **Refs:** T031 (directive, entry gate); ADR-041; T004/T007/T008 (the drift
  incident); T029/T030 (the "do not assert unexecuted behaviour" policy this
  entry applies twice)
- **M2 delivered — red first, as required.** `tools/lockfile.py` (offline
  fingerprint/parse helpers) and `tests/test_dependency_lock.py` (16 tests).
  Executed on the owner's host: **14 failed, 2 passed**, matching the prediction
  exactly. The two passes are the pure-helper cases that do not depend on a lock
  existing (`..._rejects_a_missing_fingerprint`,
  `..._changed_declaration_invalidates_the_lock`); everything asserting a
  committed lock failed for want of one. Committed red at `af7e3a2`.
- **`[FOR SOL]` platform-scope question from T031 answered by the owner:** two
  locks, one declaration set. Proceeding on that basis.
- **M3 — defect found by reading output rather than assuming it.** The first
  generated lock silently resolved **anthropic 0.117.0 → 0.120.2, openai
  2.46.0 → 2.52.0, fastapi 0.139.2 → 0.141.1, uvicorn 0.51.0 → 0.52.0,
  sentence-transformers 5.6.0 → 5.6.1**. This was not a pip-compile fault: the
  declarations carried open lower bounds, and the resolver correctly takes the
  newest satisfying release. Freezing that graph would have shipped a
  provider-SDK and web-stack upgrade *inside* the reproducibility card — the
  "opportunistic upgrades without compatibility evidence" S02A explicitly
  excludes — buried in a ~300k-line diff of hashes where review would not catch
  it. **Fix:** every runtime dependency is now pinned `==` to the version this
  repository's green suite was actually verified against, with the reasoning
  recorded inline in `pyproject.toml`. Upgrades become deliberate acts that carry
  their own verification pass.
- **Second M3 defect: the lock was not installable.** pip-tools excludes
  pip/setuptools from its output by default, but `pip --require-hashes` *rejects*
  an install whose build requirements are unpinned. The lock would therefore have
  passed every offline invariant while being unusable at the one moment it
  matters. **Fix:** `--allow-unsafe` in `PIP_COMPILE_FLAGS`, so pip==26.2 and
  setuptools==83.0.0 are pinned and hashed like everything else. The
  lock-generation workflow now also *proves* installability rather than asserting
  it (below) — the general lesson from T029/T030, applied before a reviewer had
  to find it.
- **`requirements/macos-py312.txt` generated and independently verified:**
  fingerprint header matches `declarations_fingerprint()`; **159** pinned
  requirements; **zero** unhashed entries; **zero** declared-but-absent
  dependencies; all five drifted runtime pins held at their verified versions;
  pip and setuptools present and hashed. Verified by re-deriving the fingerprint
  and re-parsing the lock in a separate interpreter, not by re-reading the
  generator's own output.
- **`.github/workflows/lockfile.yml` added for `linux-py312`.** `pip-compile`
  resolves for the platform it runs on, and this engineer's sandbox is Python
  3.10 with no container runtime (T031 recorded this constraint up front), so the
  Linux lock is generated on `ubuntu-latest`/py3.12 — *the same image the required
  job installs it on*. Chosen over a local Docker one-liner because it makes the
  lock's provenance the environment that consumes it, and makes regeneration
  repeatable rather than dependent on one laptop's toolchain. Manual
  (`workflow_dispatch`) only: a job that writes a dependency graph must never be
  an implicit side effect of a push. The job verifies the artefact offline and
  then installs it into a clean venv with `--require-hashes` plus `pip check`
  before uploading it.
- **Housekeeping:** `.pr*-comments.md`, `.pr*-rereview.md` and `.zcode/` added to
  `.gitignore`. These are local scratch copies of PR review output; the PR is the
  source of truth and the copies must never be committed as if they were.
- **Status:** M3 partially complete — macOS lock committed and verified; Linux
  lock awaits one `workflow_dispatch` run. M5–M7 (advisory scanning, SBOM,
  exceptions, Chroma architecture test, CI gates) outstanding. No claim is made
  that the Linux graph resolves until that run has executed.

### T033 — 2026-08-01 — action
- **From:** engineer, continuing T031/T032 (S02A)
- **Branch:** `chore/s02a-reproducible-dependencies`
- **Refs:** T032 (M2/M3); Sol amendment 5 on S01 (static contract + runtime
  sentinel), whose reasoning is reused here
- **M5 delivered.** `security/advisory-exceptions.yaml`, `tools/advisories.py`,
  `tests/test_advisory_exceptions.py` (21 tests, green). An exception is rejected
  unless it carries an exact advisory id, a substantive rationale, a named
  code-enforced invariant, an accountable owner, and a bounded future expiry.
  Beyond the four rejections the card required (expired, wildcard, ownerless,
  rationale-free) the schema also rejects: expiry *today* (exclusive boundary —
  an off-by-one would grant a silent extra day of suppression), duplicate
  entries, unknown invariants, malformed ids, placeholder owners/rationales, and
  expiries further than 365 days out, which are permanent exceptions wearing a
  date. Each rejection test asserts the *specific* reason, so a validator that
  rejected everything for the wrong cause would still fail.
- **The ignore list is derived, not duplicated.** CI computes pip-audit's
  `--ignore-vuln` flags from the YAML via `tools.advisories pip-audit-args`, and
  the static CI contract forbids a hardcoded `--ignore-vuln` in the workflow. A
  suppression written in the workflow would escape the schema entirely: no
  expiry, no owner, no rationale, no invariant, no test. Expired entries emit no
  flag, so a lapsed exception makes its finding reappear the day it lapses.
- **M6 delivered — and the first version of it was wrong.**
  `tests/test_chroma_embedded_only.py` enforces the invariant CVE-2026-45829's
  acceptance rests on. The first draft matched only `chromadb.<Factory>(...)` on
  the literal module name. Driving it over synthetic violations showed that
  `import chromadb as db; db.HttpClient()` and
  `from chromadb import HttpClient` both slipped past **while the test stayed
  green** — a guard that reported success without checking. Rewritten to resolve
  import aliases, and 12 parametrised cases now drive the detector over both
  alias forms plus compliant and unrelated code, so the detector's own
  sensitivity is under test rather than assumed. This is the same class of defect
  as T029/T030 and the `::ffff:` misclassification: behaviour asserted from
  reading rather than from running.
- **M7 (CI) wired.** `ci.yml` gains `lock-check` (offline, first, before any
  install so a stale lock fails in seconds), `frozen-install`
  (`--require-hashes` from the platform lock, then the project alone with
  `--no-deps --no-build-isolation`), `pip-check`, `sbom`
  (cyclonedx-py against the installed environment, uploaded with `if: always()`),
  and `advisory-scan` (last, so an overnight upstream advisory cannot mask the
  author's own test failures). `tests/test_s02a_ci_contract.py` (14 tests) is the
  static half, extending Sol's amendment-5 pattern: the load-bearing assertion is
  the negative one — **no step may perform an unfrozen `pip install`** — because
  reintroducing `pip install -e ".[dev]"` is the most natural way to "fix" a red
  lock-check and would silently undo the whole card.
- **Tool invocations verified against the real binaries, not from memory.**
  `cyclonedx-py environment --of JSON --output-reproducible -o …` and
  `pip-audit --strict --skip-editable --ignore-vuln …` were each run locally to
  confirm the flag spellings before being written into CI; the SBOM produced
  CycloneDX 1.6 with 190 components and `paper-rag` as root. Guessing flag names
  into a workflow is a red-CI-on-push waiting to happen.
- **`lockfile.yml` push trigger widened from `main` to any branch** (still
  path-filtered). The Linux lock must be producible *before* a pull request
  exists, otherwise bootstrapping it would require opening the very PR the
  missing lock would fail.
- **README bootstrap updated** to the frozen install, in Spanish to match. Only
  the live instruction was changed; the runbooks, delivery notes and handoffs
  that record `pip install -e ".[dev]"` are historical records of what was
  actually done at the time and are left intact, per the §2 append-only policy.
- **Verified here:** repo-wide `ruff check .` and `ruff format --check .` clean
  (134 files); 47 of the new tests green on the sandbox's 3.10. **Not verified
  here:** the three `test_chroma_embedded_only` tests that parse `src/` (the
  sandbox's 3.10 `ast` cannot parse the PEP 695 generics in `cli.py`), the full
  suite, and mypy. Those need the owner's 3.12 host — recorded as an explicit gap
  rather than glossed.
- **Status:** M4–M7 code complete. Outstanding: owner runs the full local gate on
  3.12; push; `lockfile.yml` produces `requirements/linux-py312.txt`; commit it;
  then open one PR once CI is green on the live head. Not merged; Sol reviews.

### T034 — 2026-08-01 — action
- **From:** owner/Codex, continuing T033 (S02A Linux-lock bootstrap)
- **Branch:** `chore/s02a-reproducible-dependencies`
- **Refs:** T033; GitHub Actions run `30682412926`
- **Pre-bootstrap gate verified on Python 3.12.13.** The full suite failed in
  exactly the four expected `linux-py312` cases because the lock did not yet
  exist; mypy, Ruff check/format, advisory validation, and the committed macOS
  lock verification were green.
- **The Linux resolver ran in its consuming environment.** The path-filtered
  `lockfile.yml` workflow completed successfully on Ubuntu/Python 3.12, uploaded
  `linux-py312-lock`, and its frozen-install and `pip check` stages passed. The
  downloaded `requirements/linux-py312.txt` independently verifies as 178 pinned,
  hashed requirements.
- **A live false-green was found in the final workflow gate.** The workflow used
  `git diff --exit-code -- requirements/linux-py312.txt` to require the generated
  lock to match the committed lock. On the bootstrap run the generated lock was
  untracked, and `git diff` ignores untracked files, so the supposedly
  load-bearing final gate passed despite no Linux lock existing in the commit.
- **The gate is now structural.** The workflow first requires
  `git ls-files --error-unmatch requirements/linux-py312.txt`, then compares the
  tracked file with the fresh resolution. The static workflow-contract test
  requires both operations, and the dependency-lock test executes the tracked-file
  assertion for every platform. This reproduces the defect at the Git boundary
  instead of inferring committedness from filesystem existence.
- **Status:** Linux lock and false-green fix are ready for the full current-head
  gate. They remain unmerged; Sol reviews and the owner merges.

### T035 — 2026-08-01 — action
- **From:** owner/Codex, continuing T034 (S02A live CI)
- **Branch:** `chore/s02a-reproducible-dependencies`
- **Refs:** T034; PR #15; GitHub Actions CI run `30682780580`
- **The first pull-request CI run found a second executed-contract failure.** Lock
  checks, the frozen dependency install, SBOM, full suite, security and concurrency
  groups, Ruff, and mypy all passed. The final advisory scan failed because the
  project itself had been installed with `pip install -e .`: `pip-audit --strict`
  treats the editable distribution as a collection error even when
  `--skip-editable` is present.
- **Fixed without changing the audited trust object.** The roadmap and ADR require
  scanning the frozen installed environment. `paper-rag` itself is an unpublished
  first-party editable distribution, so `--skip-editable` is intentional; the
  dependencies installed from the hashed lock remain the audit target. Removed
  `--strict`, whose only effect here was to convert that requested skip into a
  collection failure. Vulnerability findings still make `pip-audit` exit nonzero.
  The static CI contract now requires `--skip-editable` and forbids combining it
  with `--strict`, reproducing the exact failed command shape.
- **Status:** PR #15 remains draft and unapproved until the replacement live-head
  CI is fully green. Sol reviews; the owner merges.
### T036 — 2026-08-01 — action
- **From:** owner/Claude (Cowork), starting S02B per the roadmap and
  `docs/plans/guide-plan-remediation-to-product.md`
- **Branch:** `fix/s02b-canonical-paths` (from `main` = `cb55fe6`; independent of PR #15)
- **Refs:** roadmap §3 S02B; `docs/plans/hardening-s02b-canonical-paths.md`
- **Plan first, then red, then green.** The per-card plan was drafted from code reading and
  then corrected by implementation: (1) a missing `config.yaml` already fails closed via
  `ConfigError`, so the headline resolution defect is the *advisory, per-consumer* resolver
  trio (`Runtime.path`, `gui _resolve_path`, and `browse.py:141`'s raw bypass), not silent
  bootstrap; (2) `config_hash` covers `model_dump()`, so anchoring lives in a `PrivateAttr`
  config root + `resolved_paths` property to keep hashes machine-independent — a dedicated
  test pins this; (3) the startup audit would have blocked `storage migrate-permissions`
  itself, so the two storage commands explicitly bypass it (`Runtime.skip_storage_audit`).
- **Change:** new `paper_rag/storage.py` (0700/0600 creation helpers, stat-only audit,
  dry-runnable tighten); `AppConfig.resolved_paths` as the single resolver; fail-loud default
  config discovery; `Database.connect` creates the DB 0600 before SQLite opens it (sidecars
  inherit); GUI `_build_deps` anchors `config_root`; browse upload writes owner-only files;
  `paper-rag storage audit|migrate-permissions`; runbook
  `docs/runbooks/s02b-storage-migration.md`; 11 tests in `tests/test_s02b_storage.py`.
- **Verified here (sandbox, owner-supplied CPython 3.12.13 aarch64, fresh-resolved deps
  without sentence-transformers/torch — NOT the frozen lock):** the 11 new tests red on
  `main` (9 failures) via a throwaway worktree, green on the branch; `test_config`,
  `test_db`, `test_cli`, `test_s01_containment` green; the full suite minus the four
  e2e files (real embedder required) passes 100% with 2 skips; `mypy src/paper_rag` clean
  (86 files); repo-wide Ruff check/format clean at pinned 0.15.22. **Not verified here:** the
  frozen-install gate and the four e2e suites.
- **Status:** unmerged; owner runs the full local gate on the frozen 3.12 install; Sol
  reviews; the owner merges.

### T037 — 2026-08-01 — action
- **From:** Sol re-review of PR #16 (four P1 merge blockers), continuing T036
- **Branch:** `fix/s02b-canonical-paths`
- **Refs:** PR #16 review; `docs/plans/hardening-s02b-canonical-paths.md`
- **All four blockers reproduced red-first** (8 new tests, all failing on the T036 head):
  (1) `is_relative_to` was lexical and `stat/chmod` followed symlinks, so
  `proj/../external` and symlinked trees could be chmodded — containment is now
  `resolve(strict=True)` against the resolved root, entries that are symlinks are
  excluded, the walk uses `os.walk(followlinks=False)`, and `tighten()` re-checks
  `is_symlink()` at the chmod site; (2) `write_private_bytes` left existing files
  loose and wrote through symlinks — writes now land in a same-directory 0600
  tempfile and `os.replace` the target, so loose files end 0600 and symlinks are
  replaced, never followed; (3) `formalization.lean_project_dir` had no canonical
  resolution — new `AppConfig.resolved_lean_project_dir` (None/absolute pass
  through; relative requires the config root), consumed by both `cli._formalization_config`
  and `GuiDeps._formalization_config` (previous GUI branch was a documented no-op);
  `Runtime.path` deleted — the property is now the only resolver; (4) recursive
  creation left 0755 intermediate parents and exports/reports used bare
  `write_text` — `ensure_private_dir` now creates each missing ancestor 0700
  explicitly, and cli reports, segment review export, eval blind export, and
  golden migration all write via the new `write_private_text`.
- **Verified here (same environment as T036):** 19/19 S02B tests green (8 were red
  pre-fix); full suite minus e2e 100% with 2 skips; mypy clean (86 files); Ruff
  check/format clean.
- **Status:** unmerged; rebased onto post-PR#15 `main` (`6da2a6f`), trace
  conflict resolved by keeping T031–T035 then T036–T037; owner runs the frozen
  gate; Sol re-reviews.

### T038 — 2026-08-01 — action
- **From:** owner/Codex, closing Sol's second review of PR #16
- **Branch:** `fix/s02b-canonical-paths`
- **Refs:** PR #16; T036–T037; `docs/plans/hardening-s02b-canonical-paths.md`
- **The remaining creation boundary was reproduced before the fix.** Four new checks failed on
  the T037 head: a relative DB path escaped through `..` and created/chmodded external storage;
  an absolute external DB path chmodded its parent; explicit report output chmodded its operator
  directory; and permission migration omitted existing golden/report trees. A fifth test pinned
  the already-safe external absolute golden/report case.
- **Ownership is now explicit end to end.** Relative configured paths are canonicalized and must
  remain under `config_root`; absolute YAML values are classified as operator-owned external
  paths. DB creation, GUI uploads, and report/export writes create sensitive files at 0600 without
  chmodding external parents. Audit and migration recursively include relative-config DB,
  chroma, raw-PDF, golden, and report trees while excluding every absolute-config tree even when
  it happens to lie beneath the config root.
- **Verified locally on the owner's frozen Python 3.12 environment:** 24/24 S02B tests; full suite
  551 collected / 548 passed / 3 documented skips; security-regression group green; concurrency
  group green; mypy clean (86 source files); Ruff check and format clean (136 files); `pip check`;
  macOS lock verification (159 pinned, hashed requirements); advisory exceptions valid and
  `pip-audit` clean with one reviewed exception.
- **Status:** ready to push; live-head CI and dependency-lock checks remain the merge gate.

### T039 — 2026-08-01 — security incident closure
- **From:** owner/Codex, closing the temporary credential exposure identified during the
  S02A review
- **Credential:** fine-grained GitHub PAT named `claude-temp-token`; the token value is not
  recorded here.
- **Repository investigation:** no token was found in any branch tip, reachable historical
  diff, `.git/config`, scratch review file, or `.env`. The exposure vector therefore remains
  unknown outside the repository (possible terminal scrollback or agent transcript), rather
  than being asserted without evidence.
- **Account evidence and remediation:** GitHub displayed the token as **Never used**; the owner
  permanently deleted it on 2026-08-01. The account then showed no remaining classic or
  fine-grained PATs. A live GitHub API check found zero repository Actions secrets and zero
  configured environments, so no repository/environment secret copy remains.
- **PR #15 evidence correction:** its successful review evidence was bound to PR head
  `c8095bf` before the later merge, rather than to the moving branch narrative. No unauthorized
  token use was observed; the incident is closed.

### T040 — 2026-08-01 — corrective action
- **From:** owner/Codex, post-merge forensic review of S02B
- **Branch:** `fix/s02b-corrective`, from merged `main`
- **Refs:** PR #16 immutable review head
  `aac819fdf31c230aba6920c232f0e9e7055de05a`; merge commit
  `8de06417cd0144f8359d0e4b3729c5c1d88f479c`; T036–T038
- **Frozen audit of the merged PR head:** macOS/Python 3.12 hashed install and `pip check`
  passed; 551 tests collected / 548 passed / 3 documented skips; the 120-test security group
  and 2-test concurrency group passed; mypy was clean across 86 source files; Ruff check and
  format were clean across 136 files; lock verification and the reviewed advisory scan passed.
- **Two omitted trust boundaries were reproduced red-first:** both real Chroma constructors
  created their storage directory as `0755` under umask `022`; direct GUI dependency building
  accepted and opened a group/other-writable (`0666`) database without the CLI startup audit.
- **Correction:** `VectorStore` and `EmbeddingIndex` now use `ensure_private_dir`; existing
  absolute/operator-owned Chroma directories remain untouched; configured app-owned entry
  selection is shared in `storage.py`; both CLI and GUI call that policy; GUI
  refuses unsafe writable/foreign-owned entries before database construction and logs
  disclosure-class warnings without reading contents. Executable regressions cover both real
  Chroma constructor boundaries plus GUI refusal and warning behavior.
- **Documentation:** the S02B plan status now records the merged implementation and this
  post-merge corrective follow-up instead of claiming it is a draft verified only by reading.
- **Verification on the corrective head:** a fresh hashed macOS/Python 3.12 install and
  `pip check` passed; 557 tests collected / 554 passed / 3 documented skips; the 120-test
  security group and 2-test concurrency group passed; mypy remained clean across 86 source
  files; Ruff check and format were clean across 136 files; lock verification, exception
  validation, and the derived-ignore advisory scan passed (zero findings, one reviewed ignore).
- **Scope/status:** no S03 or Phase 0a work is included. Live-head CI remains required before
  Sol re-review. The agent does not merge; the owner merges after approval.

### T043 — 2026-08-10 — corrective action
- **From:** owner/Codex, addressing Sol's second review of PR #19
- **Branch / PR:** `fix/s07-isolated-request-connections` → PR #19
- **Refs:** Sol re-review dated 2026-08-10;
  `docs/plans/hardening-s07-isolated-request-connections.md`, round 2
- **Directive:** close the remaining telemetry isolation boundary. Project-scoped GUI reports must
  constrain sessions, turns, jobs, and cost-bearing evidence in SQL, not fetch foreign rows and
  filter them after the read. Preserve whole-database CLI reports. Add metadata/relationship
  collision canaries and prove the executed GUI queries are scoped. Refresh the stale PR body.
- **Correction:** `JobsRepo.list_for_task` and `SocraticTurnsRepo.list_all_with_jobs` now accept an
  optional project id. Formalization telemetry filters jobs before parsing the untrusted
  `formalization_session_id` metadata; Socratic telemetry requires both the joined session and job
  to belong to the requested project. The real `/telemetry` route regression seeds a foreign
  formalization job claiming a local session and a local Socratic turn referencing a foreign job,
  then verifies both distinctive foreign costs are absent. Its connection-level SQL trace also
  requires the project predicates, preventing a Python-side-filter false green.
- **Local verification:** full suite **606 passed, 3 platform skips**; focused telemetry/default-CLI
  callers green; security and concurrency marker groups green; mypy clean over 87 source files;
  Ruff check and format clean over 145 files.
- **Status:** in-progress — push, exact-live-head CI, PR-body refresh, and Sol re-review remain.

### T044 — 2026-08-10 — owner exception and security-maintenance directive
- **From:** owner, after the exact-head PR #19 CI result
- **Branch / PR:** PR #19 merged; `agent/pypdf-security-update` is the follow-up branch
- **Refs:** PR #19; CI run `31423552063`; merge commit `9c72617`; T043
- **Evidence:** the corrective S07 head passed 607 full-suite tests (2 skips), 149 security
  regressions, 15 concurrency tests, mypy over 87 source files, and Ruff check/format over 145
  files. The final advisory scan alone failed because frozen `pypdf==6.14.2` is now reported for
  `PYSEC-2026-3655` and `PYSEC-2026-3656`, both fixed in 6.15.0. PR #19 did not introduce or
  modify that dependency.
- **Owner decision:** merge the S07 correction despite the red external advisory gate and solve
  the dependency issue separately. The exception was posted on PR #19 before the merge; it is not
  an advisory waiver or a claim that the check was green.
- **Maintenance scope:** bump the exact pypdf declaration to 6.15.0, regenerate the macOS and
  Linux Python-3.12 hashed locks in their consuming environments, verify frozen installs and the
  advisory scan, and publish a separate ready-for-review PR. The first isolated-worktree
  regeneration exposed that pip-compile's `# via paper-rag` comments retained the absolute
  checkout path despite `--no-header`; normalize that non-semantic path with an executable
  regression so identical graphs are stable across the normal checkout, worktrees, and CI. The
  fresh resolver also advances several open transitive dependencies; retain those visible changes
  and require the full compatibility suite rather than manually editing the generated lock. Do not
  include S04 code.
- **Status:** in-progress.

### T045 — 2026-08-10 — security-maintenance action
- **From:** owner/Codex, implementing T044
- **Branch:** `agent/pypdf-security-update`
- **Refs:** T044; Linux lock-generation run `31424806218`
- **Change:** exact pypdf pin advanced from 6.14.2 to 6.15.0. The macOS/Python 3.12 lock was
  regenerated locally; the Linux/Python 3.12 lock was downloaded from the exact first-stage CI
  run after its resolver, structural verification, and frozen-install proof passed. Both locks
  carry the new declaration fingerprint and pin pypdf 6.15.0 with hashes. Fresh resolution also
  advanced visible open transitive dependencies; none were concealed by manual lock editing.
- **Reproducibility correction:** `tools.regen_lock` now normalizes pip-compile's absolute local
  project path in both single-line and multi-line `# via` comments. An executable regression proves
  normal checkouts, isolated worktrees, and CI cannot differ solely because of checkout location.
- **Fresh macOS frozen-environment verification:** hashed install and `pip check` passed; full suite
  **607 passed, 3 platform skips**; security group **149 passed, 1 platform skip**; concurrency
  group **14 passed, 1 platform skip**; mypy clean over 87 source files; Ruff check/format clean
  over 145 files; advisory validation passed and pip-audit reported **no known vulnerabilities,
  one reviewed ignore**.
- **Status:** ready to push; the replacement Linux lock workflow and exact-head pull-request CI
  remain required before review/merge.

### T046 — 2026-08-10 — action
- **From:** owner ("Approved and merged. Proceed"), after PR #20 owner merge
- **Branch:** `agent/s04-collection-isolation`
- **Refs:** PR #20 merge commit `91399c2`; roadmap S04; ADR-042; ADR-044;
  `docs/plans/hardening-s04-collection-isolation.md`
- **Entry verification:** fetched the live PR #20 state and confirmed it owner-merged; both
  main-push workflows completed successfully on the merge commit before branching. Work began in
  a dedicated worktree, leaving the owner's pre-existing dirty checkout untouched.
- **Red-first findings:** shared Chroma, FTS, statement, technique, fusion, and model-facing
  callers had no required `CollectionScope`; a private top-ranked chunk and a deliberately leaky
  signal survived retrieval; shared-index display metadata was usable as citation evidence; empty
  scope could still reach model routing; Socratic persisted pre-serialization ids rather than the
  bounded final excerpt set.
- **Correction:** scope is mandatory through every retrieval/evaluation signal and service;
  indexes filter by canonical allowed paper ids and every downstream layer re-checks. Ask and
  Socratic hydrate canonical scoped citations, serialize escaped JSON-line excerpts only inside a
  bounded untrusted user-data block, and persist only selected ids. Policy re-authorizes the
  resolved allowed-model/retention snapshot and rejects empty scope before provider construction.
  CLI/GUI conveniences resolve the literal database collection named `default`; nullable legacy
  scope does not become a data-plane bypass. Formalization is scope/policy gated but does not
  invent corpus retrieval. S01 production egress remains closed.
- **Adversarial tests:** mixed public/private Chroma and derived-repository canaries prove zero
  private ids/text/title/authors/proof/technique content across baseline, fusion, Socratic, and
  formalization captured payloads/metadata/logs; a leaky signal is filtered twice; empty Ask and
  formalization make zero provider calls; delimiter forging and both context ceilings are pinned;
  model/retention policy snapshots are re-checked. Existing positive fixtures now establish
  canonical membership instead of relying on vector presence.
- **Local evidence so far:** the nine-test S04 security module passes; the complete compatibility
  suite passed before the final adversarial-test expansion with only the three documented
  platform skips; mypy was clean over 88 source files. Final full/marker/static/frozen dependency
  gates and exact-live-head CI remain before review.
- **Status:** in-progress; no S05+ work and no merge authorization delegated to the agent.

### T047 — 2026-08-10 — validation
- **From:** owner/Codex, completing S04's local merge gate after T046
- **Branch:** `agent/s04-collection-isolation`
- **Refs:** T046; ADR-044; `docs/plans/hardening-s04-collection-isolation.md`
- **Environment correction:** the long-lived project `.venv` was detected as stale because its
  advisory scan still reported pre-PR #20 `pypdf 6.14.2` and `aiohttp 3.14.1`. That environment
  was not used as dependency evidence. A fresh Python 3.12 environment was installed with
  `--require-hashes` from the merged macOS lock, followed by editable `--no-deps
  --no-build-isolation` project installation.
- **Fresh frozen evidence:** lock verification reported 159 pinned, fully hashed requirements;
  `pip check` passed; advisory exceptions validated; `pip-audit` reported no known
  vulnerabilities and one reviewed ignore. Full suite: 619 collected / 616 passed / 3 documented
  platform skips. Security: 159 selected / 158 passed / 1 platform skip. Concurrency: 15 selected
  / 14 passed / 1 platform skip. S04 adversarial module: 9 passed. Mypy clean over 88 source files;
  Ruff check/format clean over 147 files.
- **Status:** local gates complete; commit/push, exact-live-head CI, and Sol review remain. The
  agent does not merge.

### T048 — 2026-08-10 — corrective action and validation
- **From:** owner ("Proceed"), addressing the independent review of PR #21
- **Branch / PR:** `agent/s04-collection-isolation` → PR #21
- **Refs:** T046–T047; ADR-044; the unresolved inline P1 on
  `src/paper_rag/core/ask.py`
- **Red-first reproduction:** a scoped public lexical carrier was assigned the same identifier as
  an existing validated private ProofUnit. Fusion correctly retained the candidate's public
  `paper_id`, but final serialization looked up the colliding identifier without binding the
  returned ProofUnit to that paper. The captured provider payload contained the private statement
  and proof while its citation named the public paper. A second red-first regression showed that
  Socratic evaluation could retain pre-serialization ids and construct a provider after byte/token
  ceilings removed every excerpt.
- **Correction:** final fusion serialization accepts ProofUnit text only when the unit is
  validated, its canonical paper equals the candidate paper, and that paper remains authorized by
  the resolved scope. Chunk fallback likewise requires matching candidate id, paper, and scope.
  The same candidate-paper binding now governs fusion-evaluation proof text, parser provenance,
  v1 positive matching, and Socratic frozen-context resolution, closing the collision class at
  every remaining fused-candidate lookup.
  Socratic evaluation now derives grounding, hashes, provider metadata, and persisted context ids
  from the excerpts that actually survived serialization; a fully filtered higher-level context
  records a no-provider refusal.
- **Fresh frozen evidence:** Python 3.12 hashed-lock environment; full suite **618 passed, 3
  platform skips**; security group **159 passed, 1 platform skip**; concurrency group **14 passed,
  1 platform skip**; S04 module **10 passed**; mypy clean over 88 source files; Ruff check/format
  clean over 147 files. Lock verification reported 159 pinned, fully hashed requirements;
  `pip check` and advisory-exception validation passed; `pip-audit` reported no known
  vulnerabilities and one reviewed ignore.
- **Status:** local corrective gates complete; commit/push, exact-live-head CI, thread resolution,
  independent re-review, and owner-authorized merge remain.

### T049 — 2026-08-10 — CI formatting correction
- **From:** exact-head PR #21 CI after the final fused-candidate namespace audit
- **Branch / PR:** `agent/s04-collection-isolation` → PR #21
- **Evidence:** full Linux tests, security regressions, concurrency regressions, and Ruff lint all
  passed. Ruff format alone rejected `src/paper_rag/eval/fusion_runner.py`.
- **Root cause:** both macOS and Linux frozen locks use Ruff 0.15.22; this was not tool or platform
  drift. A readability-only manual rewrap was made after the last local formatter invocation, so
  the pushed file had never passed the final pinned format check.
- **Correction:** reran the pinned formatter on the file and reran repository-wide Ruff format and
  lint checks. The process rule is now explicit: no manual edit may follow the final format gate;
  if one does, every final gate must be rerun before push.
- **Status:** formatting-only follow-up ready to commit and push; a new exact-head CI success is
  required before review or merge.

### T050 — 2026-08-10 — directive and implementation
- **From:** owner ("Proceed"), after independent approval and owner merge of PR #21
- **Branch:** `agent/s05-fail-closed-proof-audit`
- **Refs:** roadmap S05; ADR-052; migration 0007; T046–T049
- **Entry verification:** PR #21 was confirmed merged and `main` green before a dedicated S05
  worktree was created. The owner-authorized next card is S05 only.
- **Red-first finding:** proof verification treated absence of the stdout axiom marker as an empty
  axiom list. Missing/truncated output and candidate-visible decoys therefore shared the same
  representation as an explicit clean audit.
- **Correction:** proof success now requires exactly one complete, schema-valid out-of-band audit
  envelope bound to the target, submitted and compiled source, artifact, toolchain, compiler
  attempt, and audit attempt. The allowlist and `sorryAx` rejection apply only to that envelope;
  raw stdout/stderr remain diagnostic. Initial and candidate code use the same gate. Persistence
  binds the final source to the exact compiler/audit step and records the structured evidence.
  Host subprocess execution reports audit-incomplete until S06 provides the confined producer.
- **Schema/history:** append-only migration 0007 marks historical compiler runs explicitly
  `incomplete` with null audit evidence. Existing migrations remain byte-identical. The roadmap's
  colliding ADR reservations are corrected without rewriting accepted ADR-043 (S07) or ADR-044
  (S04): S05 uses ADR-052 and S06 is reserved ADR-053.
- **Scope:** no S06 backend, host-execution enablement, proof-search/proposition expansion,
  `PROOF_*` state migration, or S08+ work.
- **Fresh frozen evidence:** Python 3.12 hashed-lock environment; full suite **634 passed, 3
  platform skips**; security group **175 passed, 1 platform skip**; concurrency group **14 passed,
  1 platform skip**; mypy clean over 89 source files; Ruff check/format clean over 148 files. Lock
  verification reported 159 pinned, fully hashed requirements; `pip check` and advisory-exception
  validation passed; `pip-audit` reported no known vulnerabilities and one reviewed ignore.
- **Status:** local gates complete — commit/push, exact-live-head CI, and independent review
  remain. The agent does not merge.

### T051 — 2026-08-10 — independent-review correction
- **From:** owner ("Proceed"), after the independent review of PR #22
- **Branch / PR:** `agent/s05-fail-closed-proof-audit` → PR #22
- **Refs:** T050; independent review comment on PR #22
- **Red-first reproduction:** a `ProofAuditEnvelope` made invalid through Pydantic
  `model_construct` or unchecked `model_copy` passed `model_validate` because existing instances
  were not revalidated; an arbitrary non-JSON object entered the raw carrier and failed only when
  serialized; non-digest strings satisfied all `*_hash` fields; two identical compiler/audit
  steps were accepted and persistence selected the last row by query order.
- **Correction:** envelope instances now revalidate always, the carrier admits only JSON-safe
  values, and all source/artifact hashes require lowercase 64-hex SHA-256. The success binder
  requires exactly one matching step. Compiler-run insertion returns row ids aligned with the
  current result's steps, and success metadata binds directly to that inserted id rather than
  querying across prior same-job retry rows.
- **Adversarial coverage:** constructed and copied malformed model instances, non-JSON carrier
  objects, all three bad hash shapes, and duplicate matching attempts fail closed. Duplicate
  persistence leaves generated source unchanged and records `goals_closed: false`.
- **Fresh frozen evidence:** full suite **641 passed, 3 platform skips**; security group **179
  passed, 1 platform skip**; concurrency group **14 passed, 1 platform skip**; mypy clean over 89
  source files; Ruff check/format clean over 148 files. Lock verification reported 159 pinned,
  fully hashed requirements; `pip check` and advisory-exception validation passed; `pip-audit`
  reported no known vulnerabilities and one reviewed ignore.
- **Status:** local corrective gates complete — corrected-head commit/push/CI, independent
  re-review, and conditional owner-authorized merge remain.

### T052 — 2026-08-10 — directive and implementation
- **From:** owner ("Proceed"), after independent approval and merge of PR #22
- **Branch:** `agent/s06-confined-lean-backend`
- **Refs:** roadmap S06; ADR-053; S02B/S05/S07 accepted prerequisites
- **Entry verification:** PR #22 and its exact merge commit were confirmed merged; the main-push
  CI completed successfully before branching. S06 is the only authorized card.
- **Red-first defect:** both production construction seams still referenced the ADR-033 host
  subprocess runner. That process retained owner filesystem/process authority and had no trusted
  S05 audit producer. The S06 protocol, runtime-absence refusal, separated audit, staging-link
  rejection, and hard-ceiling tests did not exist and failed at import before implementation.
- **Correction:** remove the host runner and public exports. Production now constructs only a
  digest-pinned Docker-compatible backend. The owner project is provenance-only and never mounted;
  image-contained dependencies are selected. Compile and audit use separate non-root,
  no-network, read-only containers and private exact-file stages. The stopped artifact is bounded,
  copied, and hash-bound before a second trusted audit process; strict host post-processing alone
  writes the S05 envelope. Runtime/image absence, malformed/trailing/conflicting/truncated audit,
  or any timeout/cancel/resource failure remains non-success with no host fallback.
- **Ceilings/CI:** config cannot exceed 64 PIDs, 4 MiB combined output, 256 MiB scratch, 60 seconds,
  4 GiB memory, 256 file descriptors, or one CPU. A distinct required Linux `sandbox-e2e` job
  drives the production Docker orchestrator with a hostile canary image built from a digest-pinned
  base; the unconditional workflow-contract test detects removal or rewiring of that job.
- **Gate/scope:** `real_lean_execution` remains `Literal[False]`; lifting it requires a separate
  explicit reviewed change after S06 owner merge. No proof-state migration, owner-project mount,
  alternate runtime, remote-RAG/PDF work, or S08+ implementation is included.
- **Fresh frozen evidence:** Python 3.12 hashed-lock environment; full suite **640 passed, 6
  platform/OCI skips**; security group **185 passed, 1 platform skip**; concurrency group **14
  passed, 1 platform skip**; mypy clean over 90 source files; Ruff check/format clean over 153
  files. Lock verification reported 159 pinned, fully hashed requirements; `pip check` and
  advisory-exception validation passed; `pip-audit` reported no known vulnerabilities with the
  reviewed exception applied.
- **Status:** local gates complete — commit/push, exact-live-head Linux CI (including the real OCI
  job), and independent review remain. The agent does not merge.

### T053 — 2026-08-10 — independent-review corrections
- **From:** owner ("When you finish, if approved merge"), requesting an independent audit of PR
  #23 before conditional merge
- **Branch / PR:** `agent/s06-confined-lean-backend` → PR #23
- **Review findings:** the initial head reset the full timeout for the audit container, allowing
  compile plus audit to approach twice the configured wall ceiling. The Linux network canary used
  `host.docker.internal`, which is ordinarily unresolved and could pass without testing routing.
  The supposedly local/minimal Docker CLI environment could still discover owner Docker context,
  configuration, or a remote endpoint. Python's default JSON decoder also silently accepted
  duplicate audit object keys.
- **Correction:** compile and audit now consume one monotonic wall deadline, including image
  inspection and container creation. The real Linux canary attacks the numeric Docker bridge
  gateway. Docker commands use the standard local Unix socket with a nonexistent home/config and
  no inherited context or proxy variables. Audit decoding rejects duplicate keys at every object
  depth. New regression tests prove reduced/no audit launch after compile budget consumption and
  the exact host CLI environment.
- **Fresh corrective evidence:** Python 3.12 hashed-lock environment; full suite **644 passed, 6
  platform/OCI skips**; security group **188 passed, 1 platform skip**; concurrency group **14
  passed, 1 platform skip**. Mypy remained clean over 90 source files and Ruff check/format over
  153 files. Lock, advisory-exception, and dependency consistency checks passed.
- **Status:** corrected commit/push and exact-head Linux CI must pass before the independent
  approval decision. No merge has occurred.

### T054 — 2026-08-11 — directive and implementation
- **From:** owner ("Proceed"), after independent approval and merge of PR #23
- **Branch:** `agent/s08-bounded-provider-execution`
- **Refs:** roadmap S08; `docs/plans/hardening-s08-bounded-provider-execution.md`; accepted S01 and
  S07 prerequisites
- **Entry verification:** PR #23's durable merge commit `2b25b6e` was confirmed on `main`, and the
  S08 branch was created from that exact accepted state. S08 is the only card in scope.
- **Red-first defects:** both SDKs retained their own default retries beneath the application retry
  loop; `RetryPolicy` had neither an absolute monotonic deadline nor cancellation; scalar request
  timeouts did not separately bind connect/read/write/pool phases; CLI and GUI registry creation
  rebuilt transports and connection pools; and simultaneous provider/task sends had no bounded
  admission control.
- **Correction:** SDK retries are fixed at zero. Validated provider execution policy supplies the
  sole application attempt limit, one overall deadline, four phase timeouts, and per-task
  concurrency/backpressure. Every attempt is rebuilt with phase limits clamped to its immediately
  remaining budget. Retry refuses late backoff/send and observes cooperative cancellation after a
  current bounded attempt. Saturation fails fast with a controlled provider error. CLI and GUI
  registries share wrapped clients/pools through a thread-safe transport-specific cache key.
  Retry logging records error types, never provider messages or prompts.
- **Adversarial evidence so far:** a real loopback 429 server receives exactly three sends; SDK
  constructor spies observe `max_retries=0`; injected-clock tests bind all attempt phases and
  terminate a stalled call at the fake deadline; cancellation stops later work; synchronized
  saturation respects one concurrent send and leaves `/healthz` responsive. A broad stalled
  loopback smoke test remains below its external ceiling. Targeted provider/GUI suites and mypy
  are green. Final frozen full/marker/static/dependency gates and exact-live-head CI remain.
- **Scope/gate:** remote generation stays `Literal[False]`; no S09+, fallback, worker, approval,
  capability-lift, or paid-provider work is included. The agent does not merge.

### T055 — 2026-08-11 — local validation and independent pre-publish audit
- **From:** owner/Codex, completing S08's local merge gate after T054
- **Branch:** `agent/s08-bounded-provider-execution`
- **Independent audit correction:** provider-call retry rows and terminal job rows previously kept
  a redacted provider error string. Redacting credentials alone does not prove that an upstream
  error cannot echo prompt text. Persistence now stores only the normalized error type and status;
  a regression injects a provider error containing a private prompt fragment and proves it occurs
  in neither telemetry table. The surfaced exception remains useful to the local caller. The audit
  also found that nonzero backpressure wait could consume deadline after phase timeouts were
  computed; the transport wrapper now deducts admission time and reclamps every phase immediately
  before the real send, with an injected-clock regression.
- **Fresh frozen evidence:** Python 3.12 hashed-lock environment; full suite **657 passed, 6
  platform/OCI skips**; security group **198 passed**; concurrency group **18 passed**; mypy clean
  over 90 source files; Ruff check/format clean over 154 files. Lock verification reported 159
  pinned, fully hashed requirements; `pip check` and advisory-exception validation passed;
  `pip-audit` found no known vulnerabilities with one reviewed exception applied.
- **Status:** local gates and independent diff audit complete. Commit/push, exact-live-head Linux
  CI (including the existing required OCI job), and independent PR review remain. No merge has
  occurred.

### T056 — 2026-08-11 — independent-review corrections
- **From:** owner ("Proceed"), addressing the independent changes-required review on PR #24
- **Branch / PR:** `agent/s08-bounded-provider-execution` → PR #24
- **Refs:** T054–T055; independent review comment on PR #24
- **Red-first reproduction:** a valid OpenAI-compatible response dripped one byte every 10 ms and
  succeeded after 2.355 seconds despite a 150 ms logical deadline, proving that HTTPX phase
  inactivity values were not a total deadline. A saturated partition with 50 ms remaining and a
  one-second configured admission wait returned only after its slot opened around 250 ms. The GUI
  saturation test also used a wrapper unrelated to the app under test.
- **Correction:** the reusable hardened HTTP client now uses a deadline-aware HTTPCore network
  backend. One attempt timer registers and closes only the streams used in its context at the
  absolute deadline; each socket operation is also clamped to the then-current remainder. This
  interrupts slow headers/body progress without closing the shared pool or another request's
  connection. Admission waits are clamped to remaining request budget and fail terminally without
  a send. Retry rejects a result/error observed after deadline. The GUI regression now drives two
  real `/ask` requests through one shared bounded provider, observes the controlled saturation
  response, and checks `/healthz` while the first request remains blocked.
- **Scope:** no S09+ work or capability lift. Full frozen/local gates, corrected-head push/CI, and
  independent re-review remain before any merge.

### T057 — 2026-08-11 — corrected-head local validation
- **From:** owner/Codex, completing the PR #24 review-correction gate after T056
- **Branch / PR:** `agent/s08-bounded-provider-execution` → PR #24
- **Independent audit refinement:** the response-release path disarms its deadline stream registry
  under the same lock used by expiry before returning a completed connection to the shared pool.
  Therefore a timer cannot copy an active stream and later close it after another request has
  borrowed the connection. The slow-drip regression additionally proves that the same client/pool
  completes a subsequent fast request after interrupting the timed-out stream.
- **Fresh frozen evidence:** Python 3.12 hashed-lock environment; full suite **658 passed, 6
  platform/OCI skips**; security group **199 passed**; concurrency group **19 passed**; mypy clean
  over 91 source files; Ruff check/format clean over 155 files. Lock verification still reports
  159 pinned, fully hashed requirements; dependency consistency, advisory-exception validation,
  and audit remain clean with the one reviewed exception applied.
- **Status:** all local corrected-head gates and a fresh implementation audit are complete.
  Commit/push, exact-head Linux CI, and one final independent review remain before conditional
  merge.

### T058 — 2026-08-11 — directive and implementation
- **From:** owner ("Proceed"), after independent approval and merge of PR #24
- **Branch:** `agent/s09a-atomic-job-leases`
- **Refs:** roadmap S09A; ADR-045; migration 0008; accepted S07 + S08 prerequisites
- **Entry verification:** PR #24's durable merge commit `32a9185` was confirmed on `main`; its
  main-push CI run completed successfully on that exact commit before this dedicated branch was
  created. S09A is the only authorized card.
- **Red-first defect:** the original global task/key uniqueness had no project/action identity,
  durable attempt ledger, fence, pre-send/post-send distinction, or retention-bound replay
  artifact. The new adversarial module initially failed at import because no generation-result
  repository existed.
- **Correction:** append-only migration 0008 rebuilds `jobs` with project/action uniqueness and
  indexed typed scopes, records every acquired fence in `job_execution_attempts`, and adds a
  bounded `generation_results` artifact tied by foreign key and trigger to the exact active
  attempt/hash/retention owner. Atomic repository operations implement claim, renew, pre-send
  reclaim/reject, in-flight/indeterminate transitions, fenced completion, and owner tombstoning.
  Historical jobs migrate conservatively to `indeterminate`; old migrations remain byte-identical.
- **Adversarial evidence so far:** 32 synchronized independent connections yield one lease;
  expired pre-send ownership is fenced while expired in-flight work becomes indeterminate; stale
  writes and forged result bindings fail; cross-project identity is independent; hash collisions
  reject; owner purge removes replayability and a new durable action remains independent.
- **Scope:** provider registry execution/replay remains S09B. No approval/budget, worker, chat,
  capability-lift, remote-send, or paid-provider work is included.
- **Fresh frozen evidence:** Python 3.12 hashed-lock environment; full suite **664 passed, 6
  platform/OCI skips**; security group **203 passed**; concurrency group **20 passed**; mypy clean
  over 91 source files; Ruff check/format clean over 156 files. Lock verification reported 159
  pinned, fully hashed requirements; dependency consistency, advisory-exception validation, and
  audit passed with one reviewed exception.
- **Status:** local merge gate complete. Commit/push, exact-live-head CI, and independent review
  remain. The agent does not merge.
