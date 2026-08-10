# Forensic remediation roadmap — one bounded PR at a time

**Owner:** juanfers1

**Implementer:** GLM 5.2 max, one implementation PR per task.

**Reviewer:** Sol/Codex reviews every implementation PR before merge.

**Scope authority:** this plan governs remediation of the July 2026 forensic audit. It does not
start PR-6 product scope or authorize unrelated refactors.

Stable `Sxx` card IDs are deliberately independent of GitHub PR numbers and product milestone
numbers. Product PR-6 remains reserved for the full `PROOF_GENERATED → PROOF_VERIFIED` state path;
the hardening cards below must not introduce or persist `PROOF_*` statuses.

## 0. Why this is a program, not one PR

The conventional full-suite, type, lint, and formatting baseline is healthy, but isolated
adversarial checks found failures outside that suite: cross-collection retrieval, fail-open proof
evidence, host-accessible Lean execution, shared-connection SQLite corruption, retry amplification,
duplicate paid calls, unbounded uploads, and broken browser workflows.

The changes below are deliberately split by trust boundary. GLM receives **one PR card at a time**.
It must not implement later cards early, even when a nearby cleanup looks convenient.

Current release posture is **NO-GO for every remote RAG generation over the shared index**, for any
model-generated Lean executed on the host, and for untrusted PDF upload/parsing through the GUI or
ingestion entry points. A request selecting a nominally public collection can currently retrieve
private text, so containment is not visibility-specific; the current PDF path also buffers the
whole upload and parses it on the host. S01 blocks all three paths. Remote RAG is eligible for
explicit re-enable only after S03+S04+S07+S08+S09B+S10, Lean only after S02B+S05+S06+S07, and
untrusted PDF ingestion only after S11+S12A+S12B.

Severity vocabulary:

- **P0:** release blocker; keep the affected capability disabled until its exit gate passes.
- **P1:** high risk to integrity, availability, privacy, or spend.
- **P2:** material correctness, latency, or product failure.
- **P3:** polish or maintainability after the higher-risk boundary is sound.

## 1. Rules that apply to every implementation PR

1. Branch from the latest green `main`; do not stack on an unmerged implementation PR unless this
   plan explicitly marks the dependency.
2. Start by reproducing the named defect with a failing deterministic test. Never use a live paid
   provider, a real secret, or the owner's corpus in a test.
3. Change only the named scope. No drive-by formatting, dependency updates, architecture rewrites,
   or UI redesign.
4. Existing migrations and accepted ADRs are append-only. Add a migration or superseding ADR where
   the card requires one; never edit historical decisions to make the new implementation appear
   consistent.
5. Fail closed at every trust boundary: unknown collection, missing audit evidence, absent sandbox,
   unknown capped cost, expired approval, duplicate execution claim, or oversized input.
6. Preserve provenance. Persisted evidence must be bound to the exact source/input hash and the
   exact execution attempt that produced it.
7. Run the card's targeted checks plus:

   ```bash
   .venv/bin/python -m pytest
   .venv/bin/python -m mypy src/paper_rag
   .venv/bin/python -m ruff check .
   .venv/bin/python -m ruff format --check .
   ```

8. A PR is ready for review only when required CI on the **current PR head** is
   `completed/success`. Do not cite a rebase-volatile SHA as durable evidence.
9. The PR body must include: defect reproduced, root cause, scope, non-goals, migration/rollback or
   compatibility notes, tests, and remaining risks.
10. GLM must not merge. Sol/Codex reviews; the owner merges after approval.
11. A touched threat area may have no skipped or expected-failure regression tests. Security,
    concurrency, sandbox, and browser regressions must run in required CI, not an optional external
    job.
12. Concurrency tests use barriers/events and deterministic inputs; deadline tests use fake clocks
    where practical. Do not use probabilistic sleeps as correctness evidence.
13. Every migration test upgrades a populated previous-schema fixture, preserves data, is safe on a
    second startup, and finishes with clean `PRAGMA integrity_check` and `foreign_key_check`.
14. Each implementation PR adds a short `docs/plans/hardening-sxx-<slug>.md` before code, following
    the existing entry-gate → objective → ADR/migration → milestones → tests → delivery pattern.
    This umbrella remains the outcome/scope authority; the per-card plan may refine interfaces but
    may not expand the card.

Architecture invariants across all cards:

- SQLite remains canonical and repositories remain narrow; no ORM or distributed database.
- The GUI remains a thin adapter. Retrieval, policy, provider, budget, and verification semantics
  stay in their engine packages.
- Provider SDK use remains confined to `providers/`; retrieval remains local-only and must not
  import provider/policy implementations.
- GET remains side-effect- and provider-cost-free.
- Provider telemetry does not become a store for full private prompts or responses.
- `STATEMENT_ELABORATED` stays distinct from proof verification; security hardening emits no
  `PROOF_*` status.
- New runtime/dev dependencies require the existing dependency-approval discipline and a locked,
  network-free default test path.

Required CI job names by program completion:

- `quality`: Ruff lint/format and mypy;
- `unit-integration`: full deterministic suite and migrations;
- `security-regressions`: collection/evidence/HTTP/upload/permissions;
- `concurrency`: SQLite, leases, budgets, and single-flight;
- `sandbox-e2e`: mandatory Linux OCI canary/resource suite;
- `browser-e2e`: offline Chromium desktop/mobile and accessibility flows;
- `dependency-audit`: frozen install, SBOM, advisory policy, and `pip check`;
- `performance-contracts`: deterministic query/work/cardinality limits, with timing trends separate.

## 2. Program map

| PR | Title | Depends on | May run in parallel with |
|---|---|---|---|
| S01 | Emergency containment and honest defaults | plan merged | S02A, S02B |
| S02A | Reproducible dependencies and advisory CI | plan merged | S01, S02B |
| S02B | Canonical paths and private local storage | plan merged | S01, S02A |
| S03 | Build canonical collection scope and scoped derived indexes | S01 | S05 |
| S04 | Enforce collection isolation before provider serialization | S03, S07 | S06 |
| S05 | Make Lean proof audit evidence fail closed | S01 | S03 |
| S06 | Replace host Lean execution with a confined backend | S02B, S05, S07 | S04 |
| S07 | Give each request an isolated SQLite connection | S01 | S08 |
| S08 | Bound provider retries, deadlines, and concurrency | S01 | S07 |
| S09A | Add atomic job leases and generation-result artifacts | S07, S08 | — |
| S09B | Enforce single-flight provider execution and replay | S09A | — |
| S10 | Bind cost preview and confirmation to one consumable approval | S09B | — |
| S11 | Harden the loopback browser boundary | S01 | S07, S08 |
| S12A | Add bounded atomic upload storage and ingestion staging | S02B, S04, S07, S11 | — |
| S12B | Confine PDF parsing and publish complete ingestion | S06, S12A | — |
| S13A | Add the durable runner/status/cancel foundation | S09B, S11 | — |
| S14A | Add conversation/message schema and repositories | S04, S09B | S13A |
| S13B | Migrate Ask to the durable runner | S10, S13A, S14A | — |
| S14B | Add contextual chat routes and bounded history | S13B, S14A | — |
| S13C | Migrate Socratic hints to the durable runner | S10, S13A | S14B |
| S13D | Migrate formalization and proof search | S06, S10, S13A | S13C, S14B |
| S13E | Migrate PDF ingestion to the durable runner | S12B, S13A | S13C, S13D, S14B |
| S15 | Correct workflow and UI contracts | S04, S10, S13C, S13D, S13E, S14B | — |
| S16 | Make rendering, mobile, and accessibility production-ready | S11, S13C, S13D, S13E, S14B, S15 | S17 |
| S17 | Remove full scans and add performance budgets | S04, S07, S13C, S13D, S13E, S14B | S16 |

Parallel work means separate branches from the same merged base. Merge them one at a time, rerun CI,
and rebase the second branch after the first merge. Do not create a chain of unreviewed stacked PRs.
The `Depends on` column lists functional dependencies; migration-bearing cards also obey the
reserved merge order below even when their code can be developed earlier.

### Finding-to-card coverage

| Forensic finding | Closing card(s) |
|---|---|
| Host-accessible model Lean / fail-open network fallback | S01, S02B, S05, S06, S07 |
| Missing axiom audit accepted as clean | S05 |
| Cross-collection/project retrieval and provider egress | S01, S03, S04, S07 |
| Shared SQLite transaction corruption | S07 |
| Nested retries, unbounded provider wait, worker saturation | S08, S13A, S13C |
| Duplicate paid calls and unsafe stale-job restart | S09A, S09B |
| Unknown-cost cap bypass and replayable confirmation | S10 |
| Attacker Host/Origin, pre-check body buffering, CDN/CSRF/query leaks | S11 |
| PDF memory/bomb/collision/partial-index/data-loss paths | S01, S11, S12A, S12B |
| Synchronous long requests without progress/cancel | S13A, S13B, S13C, S13D, S13E |
| One-shot Ask rather than contextual chat | S14A, S13B, S14B |
| Broken picker, Socratic N5, false fallback/model/cost labels | S15 |
| Flattened math output, mobile/focus/accessibility failures | S16 |
| Full scans, N+1 work, missing pagination/performance gates | S17 |
| Dependency drift/advisory policy/world-readable local data | S02A, S02B |
| Retrieved-text instruction injection/content integrity | S04, S16 |

### Existing authority and documented drift

Several cards restore already-accepted invariants; historical ADRs must not be rewritten:

- ADR-036 promises no runtime CDN, while KaTeX currently loads from jsDelivr.
- ADR-040's intended GUI dependency boundary assumes request-safe repository access, while the app
  shares one SQLite connection across worker threads.
- ADR-011 describes pinned dependencies, while runtime/dev requirements currently use open lower
  bounds without a lock.
- ADR-033 calls the Lean runner a sandbox, but its host process retains filesystem/process access
  and network denial can fail open when the OS mechanism is unavailable.
- ADR-039 says cost caps remain authoritative, while absent pricing makes the shipped caps
  unenforceable.

New architecture decisions require a new ADR; straightforward restoration of an existing invariant
does not. Because several schema/ADR cards can be developed in parallel, this roadmap reserves their
identities to prevent collisions. Migration-bearing PRs may develop in parallel but merge in the
listed order and rebase/retest after the preceding migration lands.

| Reserved artifact | Owning card | Decision/schema |
|---|---|---|
| ADR-041 | S02A | dependency lock and advisory policy |
| ADR-042 | S03 | collection identity as a data-plane invariant |
| ADR-052 | S05 | structured fail-closed proof audit evidence (043 was already assigned) |
| ADR-053 | S06 | confined OCI execution superseding ADR-033 (044 was already assigned) |
| ADR-045 | S09A | execution leases, fencing, indeterminate outcomes, result artifacts |
| ADR-046 | S10 | DB-backed approvals and budget reservations |
| ADR-047 | S11 | hostile-browser loopback boundary and local assets |
| ADR-048 | S12A | ingestion staging/publish/compensation |
| ADR-049 | S13A | durable worker/progress/cancellation lifecycle |
| ADR-050 | S14A | conversation retention, frozen scope, branching, deletion |
| ADR-051 | S16 | safe rich rendering and browser-test dependencies |
| migration 0007 | S05 | audit/backend evidence identity; historical audit incomplete |
| migration 0008 | S09A | job scope/attempt leases and `generation_results` |
| migration 0009 | S10 | approval receipts and budget reservations |
| migration 0010 | S12A | ingestion staging/readiness/outbox |
| migration 0011 | S13A | worker progress/events/cancellation |
| migration 0012 | S14A | conversations/messages/source links |
| migration 0013 | S17 | pagination/query indexes |

Applied migrations 0001–0006 remain byte-identical. A newly discovered schema need must update this
roadmap or use the next unused number; it must not take another card's reservation.

### Program defaults proposed by this roadmap

These defaults keep individual GLM tasks unblocked. A later owner decision may supersede them in the
relevant implementation PR before code is merged. They do not substitute for the new ADRs required
by S02A, S03, S05/S06, S09A, S10, S12A, S13A, S14A, and S16.

- **Confined Lean:** a Docker-compatible OCI CLI backend with a digest-pinned image and no host
  fallback; support that one documented contract before partially supporting other runtimes.
- **Unknown capped cost:** fail closed. An explicit override, if later desired, needs its own
  source-bound approval and policy decision.
- **Browser tests:** Playwright Chromium plus an accessibility scanner are accepted as dev-only
  dependencies, subject to the normal dependency review.
- **Background work:** a bounded, SQLite-backed in-process worker; Redis/distributed workers remain
  out.
- **Dependency lock:** preserve ADR-001's pip/setuptools workflow unless S02A's new ADR explicitly
  supersedes its no-uv decision. Commit one machine-verifiable lock and use its frozen install mode
  consistently; do not maintain competing lock formats.
- **Conversation retention:** complete messages may be persisted locally until explicit deletion;
  provider context is deterministically bounded, collection/mode are frozen per conversation, and
  editing a prior message creates a branch rather than mutating history.

## 3. Block A — immediate containment

### S01 — Emergency containment and honest defaults

**Objective:** prevent the known P0 paths from operating while their structural fixes are pending.

**In scope**

- Add explicit, fail-closed capability gates for every remote RAG generation while retrieval scope
  is unproven, regardless of the collection's displayed visibility, for real Lean execution, and
  for untrusted PDF upload/parsing through the GUI or ingestion entry points.
- Default real Lean execution to disabled. Fakes remain available in tests.
- Refuse remote generation when retrieval scope cannot be proven; do not silently downgrade to
  global retrieval.
- Refuse new untrusted PDF ingestion before buffering or invoking any host parser. Existing
  operator-provisioned fixtures and bounded fakes remain available to deterministic tests.
- Replace “Private to this machine” with accurate local/remote-processing language and display
  whether a task can send excerpts to a remote provider.
- Document the temporary gates and the exact remote-RAG, Lean, and PDF exit conditions for lifting
  each one. No intermediate card may silently lift a production gate.
- Add required CI groups for security regressions and concurrency; later cards add mandatory
  sandbox and browser groups. Include a sentinel test proving these groups really execute.

**Required tests**

- Private, default, project, and nominally public requests cannot reach a fake remote transport
  while retrieval is unscoped.
- No `SubprocessLeanCompiler` process starts while the confined backend gate is disabled.
- Untrusted PDF requests read zero body bytes and invoke zero parser processes while ingestion is
  disabled.
- Local-only paths that do not cross any gated boundary still work.
- The UI cannot claim local-only processing when the selected policy permits remote generation.

**Merge gate:** all unscoped remote-RAG transport spies, real-Lean process spies, untrusted-PDF body
read spies, and parser spies record exactly zero calls/bytes; the required security CI sentinel
executes on the current head.

**Out:** collection migration, upload/parser implementation, container implementation, visual
redesign.

**Copy-ready GLM instruction**

> Implement only S01 from `docs/plans/forensic-remediation-roadmap.md`. Add temporary fail-closed
> containment for every unscoped remote RAG request, real Lean execution, and untrusted PDF
> ingestion, plus honest UI disclosure. Start with the named failing tests. Do not implement
> collection indexing, upload storage, parsing, or a new sandbox in this PR. Keep bounded
> fakes/local-only paths usable and run every global merge gate.

### S02A — Reproducible dependencies and advisory CI

**Objective:** local and CI installs use one reviewed dependency graph and machine-verifiable
advisory policy.

**In scope**

- Add ADR-041 selecting the lock mechanism. Preserve ADR-001's pip/setuptools/no-uv decision
  unless that ADR explicitly supersedes it with owner-reviewed rationale.
- Commit one lock with exact resolved versions and hashes where the selected format supports them;
  make local bootstrap and CI use its frozen/check mode. ADR-041 must name the exact executable
  `lock/check` and `frozen install` commands; both run in CI.
- Pin CI/dev tooling so local and CI commands use the same Ruff/mypy/pytest versions.
- Add an advisory scanner, an SBOM artifact, and a machine-readable exception format containing
  exact advisory ID, rationale, embedded-only invariant, owner, and expiry.
- Record CVE-2026-45829 as conditional while only `PersistentClient` is reachable; add an
  architecture test blocking introduction of the vulnerable Chroma server API.

**Required tests**

- Lock check and frozen clean install succeed; an intentionally changed dependency declaration
  makes the lock check fail.
- `pip check` and the advisory scanner run against the frozen environment.
- Expired, wildcard, ownerless, or rationale-free advisory exceptions fail CI.
- Architecture test proves the Chroma server API is not started/imported by the application.

**Merge gate:** unlocked declarations and unreviewed direct high/critical advisories are zero; the
SBOM is generated from the frozen environment; local and CI tool versions match.

**Out:** opportunistic upgrades without compatibility evidence; path/permission changes (S02B).

**Copy-ready GLM instruction**

> Implement only S02A. Add a superseding/confirming dependency ADR, one frozen lock/install path,
> pinned quality tools, SBOM, and machine-verifiable advisory exceptions. Treat CVE-2026-45829 as
> conditional to embedded Chroma and prove the server API remains unreachable. Do not touch paths,
> permissions, or runtime features. Tests/GLM must not inspect the owner's real `.env`; normal
> production loading remains intact and secret contents never enter logs/errors/artifacts.

### S02B — Canonical paths and private local storage

**Objective:** application-owned files resolve independently of process CWD and are readable only by
their owner.

**In scope**

- Resolve every relative application-owned path against the loaded config/project root, never the
  process working directory.
- Create data directories as `0700` and secret/database/raw-PDF files as `0600`; warn or refuse on
  wrong ownership and materially unsafe permissions.
- Provide a safe operator migration command/runbook for existing files. Never print `.env`
  contents.
- Do not silently chmod an external Lean project or operator-supplied source PDF outside the
  application-owned data root.

**Required tests**

- Launching from different working directories resolves identical DB/index/raw-PDF/Lean paths.
- Under umask `022`, a temporary application data tree is still created owner-only.
- Unsafe ownership/permissions produce the documented warning/refusal without exposing contents.
- Migration dry-run and apply preserve file contents; an external path's mode remains unchanged.

**Merge gate:** newly created sensitive files have no group/other permission bits; canonical path
snapshots match across CWDs; secret contents occur zero times in logs/errors/test artifacts.

**Out:** dependency policy (S02A); container mounts (S06); upload staging (S12A).

**Copy-ready GLM instruction**

> Implement only S02B. Canonicalize application-owned paths against the config/project root and
> enforce owner-only local storage with a safe migration runbook. Tests/GLM must not inspect the
> owner's real `.env`; production may load it normally, but contents never enter logs/errors/
> artifacts. Do not chmod external Lean/PDF paths or change dependencies/runtime features.

## 4. Block B — P0 data and proof boundaries

### S03 — Build canonical collection scope and scoped derived indexes

**Objective:** resolve one explicit project/collection policy and the canonical paper membership
needed to filter every retrieval path.

**In scope**

- Add ADR-042 making collection identity a data-plane invariant rather than only ADR-037 surface
  visibility.
- Add a fail-closed `CollectionScope` containing project ID, collection ID/name, configured
  allowed-model/retention policy, and exactly `allowed_paper_ids = source_documents.external_id`
  for that project+collection. `source_document_id` is provenance, not authorization. Eliminate
  `None` and magic `default` as policy bypasses.
- Add narrow repository queries that resolve collection membership by project.
- Reuse existing `paper_id` metadata in the main Chroma and FTS chunk stores; do not re-embed the
  entire paper corpus merely to copy collection IDs.
- Treat shared-index title/authors/source-path metadata as non-authoritative. Hydrate citations and
  source metadata from the selected collection's canonical source-document row so a first-ingestion
  path cannot leak across scopes.
- Add `paper_id`/source identity metadata to statement and technique derived indexes and provide an
  explicit, idempotent resync for them.
- Missing/ambiguous legacy derived metadata is quarantined or ignored, never treated as global.
- Produce a dry-run compatibility report before resync and document restart/partial-failure
  behavior.

**Required tests**

- Scope resolution distinguishes projects and collection memberships for the same `paper_id`.
- Hydrated title/authors/source path always come from the selected collection's source-document row.
- Unknown, missing, and implicit-default input fails closed.
- Derived-index resync is resumable and a second run is a no-op.
- Missing derived metadata produces no candidate, never an unscoped candidate.
- Existing main chunks/FTS rows can be scoped through canonical paper membership without a full
  paper re-embedding.

**Merge gate:** every resolved scope has one project+collection identity; ambiguous/unknown/default
resolution returns no scope; derived candidates missing `paper_id` are zero; cross-scope citation
metadata canaries are zero.

**Out:** applying filters/provider egress re-enable (S04); staged ingestion (S12A/S12B).

**Copy-ready GLM instruction**

> Implement only S03. Add one fail-closed CollectionScope backed by canonical paper membership,
> hydrate source metadata from the scoped DB row, scope/resync the derived indexes, and reuse
> existing main-index paper IDs without a full corpus re-embed. Keep S01's remote-egress block in
> place. Do not apply retrieval filters yet or change UI.

### S04 — Enforce collection isolation before provider serialization

**Objective:** prove that selected scope constrains baseline, fusion, lexical, and proof retrieval.

**In scope**

- Require S03's `CollectionScope` in every retrieval signal and service.
- Filter main Chroma, FTS, statement, technique, Socratic, and formalization context by canonical
  allowed paper IDs; no `None` or magic `default` bypass. Empty scope returns no context and
  makes no provider call.
- Re-check every retrieved source against the selected scope immediately before prompt
  serialization and apply a configured context byte/token ceiling here.
- Serialize retrieved excerpts only in an explicitly delimited untrusted-data field/user content;
  they never become system/developer/tool instructions and grant no tool/action authority. Document
  that delimiters reduce, but cannot eliminate, probabilistic model prompt-injection behavior.
- Prove the end-to-end egress scope with captured fake transports, while leaving S01's production
  remote-RAG gate closed in this card. The collection's configured allowed-model/retention policy
  must also permit the selected provider. ADR-037 `visibility` remains a UI surface control, not
  provider authorization.

**Required tests**

- Mixed public/project/private corpus: no cross-scope IDs or text in hits, prompts, logs, or
  provider metadata for baseline and fusion.
- Unknown/default/legacy scope fails closed.
- A public selection cannot retrieve a private chunk even when the private chunk ranks first.
- Captured provider payload places adversarial retrieved text only inside the delimited untrusted
  context, never in system/tool instructions; sources/citations remain within selected spans.
- Serialized context never exceeds the configured byte/token ceiling.

**Merge gate:** cross-scope ID, text, metadata, log, and provider-payload canaries are all zero for
baseline/fusion/Socratic/formalization; empty/invalid scope causes zero provider calls.

**Exit gate:** S04 alone does not enable production egress. Only after S03, S04, S07, S08, S09B,
and S10 pass may S01's remote-RAG gate be enabled explicitly.

**Out:** picker interactivity (S15); ranking/performance tuning (S17).

**Copy-ready GLM instruction**

> Implement only S04 on top of merged S03 and S07. Require one explicit retrieval scope across all
> signals, filter at the indexes, and assert scope again before provider serialization. Add mixed-
> visibility fake-provider-payload tests and deterministic untrusted-context boundaries. Keep the
> S01 production egress gate closed; do not claim that prompt delimiters control model behavior,
> redesign ranking, or change the GUI.

### S05 — Make Lean proof audit evidence fail closed

**Objective:** verification accepts only one explicit trusted audit envelope bound to the exact
candidate and target; raw compiler stdout is never evidence by omission.

**In scope**

- Add ADR-052 defining the structured audit envelope and fail-closed behavior (ADR-043 was already
  assigned to S07 before S05 began).
- Distinguish explicit “no axioms” from missing, malformed, duplicate, conflicting, decoy, or
  truncated audit data.
- Define an out-of-band structured audit result contract supplied by a trusted execution backend,
  not a marker-framed region of stdout visible to candidate code. S05 defines and validates the
  contract; S06 supplies its real isolated producer. S01 keeps real execution disabled meanwhile.
- Bind the audit to target declaration, submitted-source hash, compiled artifact/toolchain, and
  compiler/audit attempt IDs.
- Add an explicit audit status to evidence. Any status other than one well-formed target audit is
  failure.
- Add an append-only compiler-evidence migration for audit completion/format/identity as required;
  historical rows default to incomplete and can never be upgraded by inference.
- Preserve the axiom allowlist and `sorryAx` rejection.

**Required tests**

- Missing envelope, duplicate/conflicting envelope, malformed list, wrong declaration, wrong
  attempt, decoy stdout/stderr, truncated data, hash mismatch, and `sorryAx` all fail.
- Explicit clean/no-axiom envelopes and allowlisted-axiom envelopes pass.
- Initial-code and candidate-code success paths use the same gate.
- Persistence rejects evidence from a different compiler step or source.

**Merge gate:** only one complete, schema-valid, uniquely attributable audit envelope can produce
“Goals closed”; every absent/ambiguous/malformed/raw-stdout-only case is a hard failure, and every
historical row remains audit-incomplete.

**Out:** OS/container confinement (S06); proposition/search algorithm changes.

This card preserves the current honest “Goals closed”/source-evidence behavior. It does not add a
proof-state migration, lift architecture bans, or claim `PROOF_VERIFIED`.

**Copy-ready GLM instruction**

> Implement only S05. Replace missing-output-is-empty with a source/attempt-bound structured audit
> envelope contract and migration whose historical rows are incomplete. Ignore raw stdout as proof
> evidence and add all adversarial validation tests. Do not build the real backend, broaden search,
> add `PROOF_*` states, or enable host execution.

### S06 — Replace host Lean execution with a confined backend

**Objective:** model-generated Lean must not read/write owner files, inherit secrets, spawn arbitrary
process trees, or use the network.

**In scope**

- Add ADR-053 superseding ADR-033's host-process assumptions (ADR-044 was already assigned to S04).
- Define a reusable confined-execution policy plus `LeanExecutionBackend`; production accepts only
  the Docker-compatible OCI implementation. No silent host fallback.
- Run as non-root in a digest-pinned image with a read-only root/toolchain, minimal generated input,
  bounded tmpfs scratch, empty synthetic home, `--network=none`, dropped capabilities, no new
  privileges, and PID/file/output/CPU/wall-time/memory limits.
- Never bind-mount the owner-provided project root, even read-only. Use image-contained dependencies
  or copy only a hash-manifested, explicitly allowlisted dependency closure into a fresh staging
  tree after canonical-path, no-follow, and link-escape validation. Exclude unrelated project files
  and metadata by construction.
- Compile candidate code and run the trusted S05 auditor in separately controlled inputs/processes.
  Only trusted post-processing outside candidate reach may write the structured audit channel.
- Copy only bounded compiler/audit output back. Do not mount `.env`, data stores, raw PDFs, home,
  repository metadata, or any owner project directory.
- Initial hard ceilings: 64 PIDs, 4 MiB combined captured output, 256 MiB scratch, configured
  60-second wall timeout, and configured 4 GiB memory. Lower task-specific limits remain allowed.
- Keep deterministic fakes for unit tests. The real Linux OCI escape/resource suite is required CI
  and non-skippable; local runtime absence must fail closed without making local host execution
  available.

**Required tests**

- Attempts to read a sentinel outside the container or an unallowlisted secret inside the configured
  owner project, follow a staged symlink/link escape, write the project, access network, fork beyond
  the PID limit, or flood output fail; secret canaries are absent from all captured output.
- Backend absence/refusal never degrades to the host runner.
- Timeout/cancel kills descendants and persists a non-success result.
- S05 evidence remains bound to the confined execution attempt.

**Merge gate:** host/project sentinel hashes are unchanged; outside-project and in-project
unallowlisted secret reads/output occurrences and network-listener connections are zero; the staged
tree contains exactly the approved manifest; surviving descendants are zero; copied
output/scratch/PID counts remain at or below their caps; backend absence causes zero host process
launches.

**Exit gate:** only after S02B, S05, S06, and S07 pass may S01's Lean-execution gate be enabled
explicitly.

**Out:** `PROOF_*` status migration; alternate container runtimes; PDF parser adoption (S12B).

**Copy-ready GLM instruction**

> Implement only S06 after S02B, S05, and S07. Supersede ADR-033 with a digest-pinned,
> Docker-compatible confined Lean backend and trusted out-of-band auditor, with no host fallback or
> owner-project bind mount. Stage only a hash-manifested allowlisted dependency closure and prove
> unallowlisted secrets inside the configured project are unreadable. Treat model Lean as hostile
> code, enforce every named cap, and make the real Linux sandbox suite required CI.

## 5. Block C — concurrency, providers, spend, and consent

### S07 — Give each request an isolated SQLite connection

**Objective:** remove cross-thread transaction corruption.

**In scope**

- Replace the singleton GUI connection with a connection factory/lifecycle scoped to a request or
  unit of work.
- Configure foreign keys, WAL, busy timeout, and transaction boundaries on every connection.
- Make multi-repository atomic operations receive one explicit unit-of-work connection.
- Close connections deterministically. Do not share transaction context managers across threads.
- Remove the long-lived `ChunkFtsIndex` connection held through `VectorStore`; FTS writes use the
  ingestion/request unit of work or a connection factory.
- Require project ID in every project-owned detail/mutation repository lookup/update touched by the
  GUI, including collection name resolution; guessed cross-project object IDs fail.

**Required tests**

- Synchronized unique-row creation resolves through the DB constraint without SQLite/runtime
  corruption; execution ownership remains S09A/S09B.
- Parallel Ask/Socratic/formalization fake requests preserve all foreign keys and evidence.
- One request rollback cannot erase or commit another request's write.
- Connection count returns to baseline after success, error, and cancellation.
- Project A cannot read/update/delete Project B's session, collection, or job by guessed ID.
- Post-stress `PRAGMA integrity_check` is `ok` and `foreign_key_check` is empty.

**Merge gate:** 64/64 deterministic concurrent fake requests succeed with zero unexpected
exceptions, lost committed rows, leaked connections, integrity failures, foreign-key violations, or
cross-project reads/mutations.

**Out:** provider deduplication (S09A/S09B); Postgres or multi-user support.

**Copy-ready GLM instruction**

> Implement only S07. Introduce per-request/unit-of-work SQLite connections and deterministic
> transaction ownership. Reproduce the concurrency failures first, then prove no cross-request
> rollback/commit leakage. Do not change job semantics or add Postgres.

### S08 — Bound provider retries, deadlines, and concurrency

**Objective:** one logical generation has a predictable attempt count and absolute deadline.

**In scope**

- Construct SDK clients with SDK retries disabled; keep exactly one application retry policy.
- Require connect/read/write/pool per-attempt timeouts plus one monotonic overall deadline.
- Stop retrying when the remaining deadline cannot accommodate another attempt.
- Reuse provider clients/connection pools safely instead of rebuilding every call.
- Add per-provider/task concurrency limits and fail-fast/backpressure behavior.
- Sanitize timeout/retry telemetry without recording prompts.

**Required tests**

- Local 429 server receives no more than the configured application attempt count, never nine.
- Retry/deadline correctness uses an injected monotonic clock and sleeper; one broad local-server
  smoke test checks the external bound without fragile tight timing.
- Every per-attempt transport timeout is clamped to the remaining overall budget; the first stalled
  attempt and the full logical call reach terminal timeout by the fake deadline.
- Event-controlled cancellation stops further attempts after the current bounded send.
- Saturation returns a controlled response while `/healthz` remains responsive.

**Merge gate:** actual transport sends never exceed configured application attempts; SDK retry sends
are zero; observed concurrency never exceeds the configured limit; every send timeout is at most
remaining budget; the logical call is terminal by the fake overall deadline and no later retry/
backoff begins.

**Out:** job idempotency (S09A/S09B); fallback policy or UI changes (S10/S15).

**Copy-ready GLM instruction**

> Implement only S08. Disable SDK retries, add mandatory per-attempt and overall deadlines, reuse
> clients, and add bounded concurrency/backpressure. Verify attempt counts against a local server;
> do not call paid providers and do not implement job leases.

### S09A — Add atomic job leases and generation-result artifacts

**Objective:** define durable, fenced execution ownership and replay storage before wiring provider
transports to it.

**In scope**

- Add ADR-045 for execution ownership, stale-job recovery, indeterminate remote outcomes, and
  replay semantics.
- Add the reserved append-only job migration with project-scoped idempotency, typed
  session/action scope, execution attempts/lease owner+expiry+fencing token, and indexed states.
- Add a generic local `generation_results` artifact bound to job, fenced attempt, canonical input
  hash, config/model/source hashes, bounded result content/metadata, and an explicit retention-owner
  kind/ID. Do not create chat messages early and do not store replay output in `provider_calls`.
- Include the caller's durable action/turn ID in job identity. Result artifacts are never shared
  across retention owners. Define tombstone/purge semantics so deleting an owner cannot leave a
  completed job that falsely promises a replayable result.
- Define states that distinguish safely reclaimable pre-send work from `in_flight` and
  post-send-unknown `indeterminate`.
- Implement atomic claim/renew/complete/reject operations using `INSERT ... ON CONFLICT` and
  compare-and-set transactions. A stale owner cannot write after fencing.

**Required tests**

- Populated previous-schema migration preserves jobs and marks historical execution ownership
  conservatively.
- Thirty-two synchronized claims for one project/task/key have exactly one winner.
- Lease renewal, safe pre-send recovery, expiry, fencing, and stale-owner completion behavior.
- The same task/key in two projects remains independent; different input/config/model hashes reject
  collision.
- Result artifact can be committed only by the active fenced attempt.
- Purging/tombstoning one retention owner removes replayability only for that action; an identical
  prompt under a new action ID does not collide.

**Merge gate:** 32 claimers yield one active lease; stale-owner commits are zero; cross-project
collisions are zero; job/session queries need no metadata-JSON scan; DB integrity checks are clean.

**Out:** provider registry wiring/replay (S09B); confirmation/budgets (S10); chat schema (S14A).

**Copy-ready GLM instruction**

> Implement only S09A on S07+S08. Add the execution/replay ADR, reserved migration, atomic fenced
> leases, explicit indeterminate state, and retention-owner/action-bound generation-results
> artifact with purge/tombstone semantics. Prove claim/fencing behavior without wiring provider
> transports or creating conversations.

### S09B — Enforce single-flight provider execution and replay

**Objective:** the provider registry honors S09A ownership so identical work executes at most once
when the outcome is known.

**In scope**

- Require a valid S09A fenced claim before transport; running duplicates observe/join rather than
  call, and completed duplicates replay a live `generation_results` owned by that exact action.
- Bind every provider-call row and result commit to the execution attempt.
- Pass a stable provider idempotency key where the protocol supports it.
- A crash after a send may have reached the provider becomes `indeterminate`; never resend it
  automatically. Explicit user retry creates a new attempt and preserves the prior outcome.
- Keep content out of provider telemetry and preserve error redaction.
- A completed job whose result was retention-purged/tombstoned is never silently replayed or
  automatically regenerated. A later identical prompt is a new action requiring a new S10 approval
  and fenced attempt.

**Required tests**

- Thirty-two concurrent identical registry requests cause one fake transport call and one result.
- Completed replay returns the source-bound result with zero new transport calls/cost.
- Simulated crash after send produces `indeterminate` and zero automatic resends.
- Stale owner cannot persist a response; explicit retry uses a new fenced attempt.
- Each actual send maps to exactly one provider-call attempt record.
- Purged/tombstoned result replay causes zero sends; a separately approved new action may execute
  once without colliding with the deleted action.

**Merge gate:** 32 callers → one job/active attempt/transport call/result; successful replay → zero
additional sends/cost; ambiguous crash → zero automatic resend; persisted send count equals actual
transport count; purged-result replay/automatic regeneration is zero.

**Out:** cost approval/preview semantics (S10); background worker/status (S13A).

**Copy-ready GLM instruction**

> Implement only S09B after S09A. Fence provider sends/results, single-flight running duplicates,
> replay only live results for the exact action/retention owner, and preserve indeterminate or
> purged outcomes without automatic retry/regeneration. Do not redesign confirmation UX or add
> chat/background routes.

### S10 — Bind cost preview and confirmation to one consumable approval

**Objective:** displayed consent, enforced policy, and actual execution must describe the same input
and model decision.

**In scope**

- Add ADR-046 for unknown-price policy, DB-backed approval receipts, and atomic budget
  reservations, plus the reserved append-only migration.
- Accept owner-supplied declared pricing snapshots for capped remote models; GLM must not invent
  prices. When a cap exists and pricing is absent, block before transport. `NULL` cost never behaves
  as zero.
- Make preview use the exact selected model chain; do not advertise nonexistent fallbacks or sum
  models that will not run.
- Render both the display estimate and the maximum action ceiling before confirmation, together
  with the bounded generation/iteration, retry, input, and output limits that produce that ceiling.
  Label the estimate as non-authoritative; confirmation authorizes at most the displayed ceiling,
  never an undisclosed higher amount.
- Issue a durable DB-backed approval receipt bound to action, project/session, canonical input hash,
  collection/mode, model/policy/config/pricing hashes, displayed estimate, conservative action
  ceiling, bounded call/iteration and retry counts, exact rendered-consent payload hash, expiry, and
  nonce.
- Compute the conservative action ceiling before any send from the exact serialized-input bound,
  maximum output units, every permitted generation/iteration, and every potentially billable
  retry. Use an adapter-declared exact tokenizer or a proved-conservative billable-unit bound; the
  existing heuristic character estimate is display-only and can never enforce a cap. Fail closed
  when any bound or price is unavailable.
- Atomically reserve the full action ceiling and consume the receipt once with the S09A claim, or
  atomically consume per-send sub-reservations that can never exceed that pre-approved ceiling.
  Reject direct confirmation, replay, expiry, modified inputs, or any send lacking remaining
  worst-case reservation. A signed token alone is insufficient.
- Reconcile downward with trusted actual usage once. Missing or indeterminate usage retains its
  worst-case reservation; actual usage can never increase spend beyond the already reserved ceiling.
  Enforce session caps under concurrency.

**Required tests**

- Preview estimate/chain equals runtime decision.
- Rendered maximum ceiling/counts equal the reserved/runtime ceiling/counts; tampered or stale
  rendered consent causes zero sends.
- Unknown capped cost fails closed according to the documented policy.
- Direct `confirmed=on`, replay, changed input, changed model/config/ceiling/counts, and expired
  approval fail.
- Two concurrent approvals cannot both spend the remaining session budget.
- Unicode/adversarial tokenization that defeats characters-per-token estimates remains covered by
  the conservative bound.
- Maximum-depth proof search across every permitted send/retry cannot exceed its action reservation
  or session cap; missing/indeterminate usage does not release the worst-case amount.

**Merge gate:** every invalid/replayed/expired/modified/direct approval causes zero provider calls;
one remaining budget slot has exactly one concurrent winner; preview and runtime
chain/hashes/ceiling/counts match exactly; no accepted confirmation authorizes more than the maximum
rendered to the owner; unknown capped pricing/bounds cause zero transport calls; for
Unicode-underestimate and maximum-depth proof-search fixtures, the sum of all potentially billable
sends is at most the reserved action ceiling and session cap.

**Out:** general visual polish; real multi-model fallback unless separately approved.

**Copy-ready GLM instruction**

> Implement only S10 after S09B. Add the consent/budget ADR and DB migration; bind a one-time receipt
> and conservative whole-action ceiling to exact input/scope/model/policy/config/pricing, bounded
> sends/retries, the exact rendered consent payload, and the S09A claim. Show the maximum ceiling
> and its counts before confirmation; never authorize more than the owner saw. Treat heuristic
> estimates as display-only; reserve every potentially billable send and retain worst-case
> reservation for indeterminate usage. Never invent prices; unknown capped cost or bounds fail
> before transport. Do not build a fallback engine.

## 6. Block D — HTTP boundary and ingestion

### S11 — Harden the loopback browser boundary

**Objective:** “loopback-only” remains a meaningful trust boundary in a hostile browser environment.

**In scope**

- Add ADR-047 to complete ADR-036's loopback threat model and restore its local-assets promise.
- Enforce configured loopback `Host` values and compare `Origin` against configured origin, never
  request `Host`.
- Reject oversized requests from headers/stream count before buffering; avoid buffering bodies only
  to perform CSRF validation.
- Move CSRF material out of query strings, compare tokens in constant time, and define safe
  multipart handling.
- Vendor KaTeX locally as ADR-036 requires; remove runtime CDN dependencies and inline handlers.
- Add strict CSP, frame protection, MIME sniffing protection, referrer policy, cache controls, and
  appropriate cross-origin resource headers.
- Change home prompt transport from GET query text to POST without provider side effects.

**Required tests**

- Attacker Host and mismatched Origin are rejected before route execution/body consumption.
- Attacker Host reads zero body bytes; a chunked oversize request reads at most the configured
  limit plus one bounded input chunk before 413.
- CSRF tokens never appear in generated URLs, redirects, or access-log fixtures.
- App renders and math assets load with network disabled.
- Explicit directive assertions cover normal, HTMX, error, and static responses: CSP has
  `frame-ancestors 'none'` and no remote script/style origins; frame denial, no-sniff, no-referrer,
  no-store where sensitive, and appropriate resource/permissions policies are present.

**Merge gate:** attacker Host/Origin route calls and body bytes read are zero; oversize bytes read
stay within the stream bound; external executable-resource URLs and missing required header
directives are zero; CSRF-token URL/log occurrences are zero.

**Out:** authentication/LAN hosting; PDF storage/parser work (S12A/S12B).

**Copy-ready GLM instruction**

> Implement only S11. Add TrustedHost/configured-Origin enforcement, early body limits, safe CSRF
> transport, local KaTeX, strict security headers, and POST prompt transport. Preserve loopback/no-
> auth scope; do not add accounts or implement PDF ingestion changes.

### S12A — Add bounded atomic upload storage and ingestion staging

**Objective:** accepted bytes cannot exhaust request memory, overwrite an existing paper, follow a
symlink, or become queryable before every storage layer is ready.

**In scope**

- Add ADR-048 for cross-store ingestion staging/publish/compensation/recovery; SQLite, filesystem,
  Chroma, and FTS are not falsely described as one transaction.
- Add the reserved append-only ingestion-state/outbox migration. Historical documents default to
  `legacy_unverified`/quarantined, not `ready`; new work remains `staging`. Neither state is visible
  to S03/S04 scope or retrieval.
- Stream to a private temp file in bounded chunks with a hard byte cap, incremental hash, and PDF
  magic check; stop at limit+one input chunk even without `Content-Length`.
- Use content-addressed final names, no-follow/exclusive creation, fsync, and atomic rename. A
  basename never identifies or overwrites stored content.
- Add idempotent stage/publish/compensate/reconcile operations and a startup/operator recovery
  report. Consume only S02B canonical paths.
- Promote a legacy document only after a trusted stored file hash matches the current canonical
  bytes and DB/Chroma/FTS completeness reconciles. If no trustworthy pre-migration hash exists,
  require explicit bounded re-ingestion; never infer trust from basename/path or current bytes.

**Required tests**

- Exactly-at-limit succeeds; one-byte-over and chunked oversize stop within the stream bound.
- Deceptive extension, symlink, traversal/Unicode filename, duplicate basename, duplicate content,
  and injected temp-write/fsync/rename failures.
- Existing same-name file hash remains unchanged on every failure.
- Staging rows/chunks are absent from collection scope/retrieval; interrupted stages reconcile or
  quarantine idempotently.
- Populated legacy fixtures, including a basename whose bytes were replaced, remain quarantined;
  only a hash-bound complete fixture promotes, and a row without prior trusted hash requires
  explicit re-ingestion.

**Merge gate:** original hashes changed by failed uploads are zero; bytes read stay within
limit+one bounded chunk; visible partial documents/chunks and abandoned temp files after recovery
are zero; queryable `legacy_unverified` documents and automatic promotions without a prior trusted
hash are zero.

**Out:** PDF extraction/confinement and browser publication flow (S12B); OCR; background runner.

**Copy-ready GLM instruction**

> Implement only S12A after S02B+S04+S07+S11. Add the ingestion staging ADR/migration, bounded
> streaming storage, content-addressed no-overwrite publication, and idempotent reconciliation.
> Quarantine legacy rows and promote only from a prior trusted hash plus complete cross-store
> evidence; otherwise require explicit re-ingestion. Prove staging/legacy-unverified content is
> never queryable. Do not parse PDFs, add OCR, or build background/browser flow.

### S12B — Confine PDF parsing and publish complete ingestion

**Objective:** hostile PDFs are extracted under enforced resource limits, and only fully successful
file+DB+vector+FTS work becomes ready.

**In scope**

- Reuse S06's confined OCI execution policy for the PDF parser; an ordinary subprocess is not an
  isolation boundary. Parser-backend absence fails closed.
- Enforce page, extracted-text, compression/decompression, wall/CPU, memory, output, scratch, chunk,
  and embedding-batch limits with small synthetic threshold-crossing fixtures.
- Drive S12A staging through parse → chunk → vector/FTS/DB work → publish, with compensation and
  restart recovery at every boundary.
- Repair click/touch file-picker submission and provide bounded success/error state; S13E later
  moves this work to the durable runner.

**Required tests**

- Corrupt PDF, deceptive structure, every extraction limit, parser timeout/unavailability, and
  injected failures after parse/chunk/vector/FTS/DB/publication.
- Existing file/index survives every failed replacement; same-content retry is idempotent.
- Failure leaves no ready orphan chunk/file/document; recovery removes/quarantines staging.
- Browser click/touch upload works without drag-and-drop.

**Merge gate:** original hash remains unchanged on failure; ready state is entirely old or entirely
new; ready orphan and abandoned-stage counts are zero; parser resource observations stay within all
caps.

**Exit gate:** only after S11, S12A, and S12B pass may S01's untrusted-PDF ingestion gate be enabled
explicitly.

**Out:** OCR, bulk import, durable background/progress migration (S13E).

**Copy-ready GLM instruction**

> Implement only S12B after S06+S12A. Parse PDFs through the confined backend with every named cap,
> publish only complete ingestion, compensate/recover all injected partial failures, and fix the
> click/touch picker. Do not add OCR or the durable worker.

## 7. Block E — asynchronous product behavior

### S13A — Add the durable runner/status/cancel foundation

**Objective:** establish bounded durable execution lifecycle without migrating every workflow at
once.

**In scope**

- Add ADR-049 for the SQLite-backed in-process worker lifecycle, lease integration, progress/event
  retention, restart recovery, queue bounds, shutdown, and cancellation semantics.
- Add the reserved append-only worker/event migration and a bounded runner over S09A leases. No
  Redis/distributed system.
- Add project-scoped enqueue/status/cancel primitives and HTMX/no-JS-neutral representations using a
  synthetic test task only; workflow routes remain unchanged.
- Persist monotonic progress and safe structured errors. Queue saturation applies controlled
  backpressure while liveness/reads stay responsive.
- Browser disconnect does **not** cancel durable work. Only an explicit CSRF-protected cancel action
  records cancellation. Cancellation prevents retries/result commit; a synchronous in-flight SDK
  attempt ends by its S08 deadline unless the transport supports active cancellation.

**Required tests**

- Two workers race one queued lease and one wins; progress is monotonic.
- Explicit cancel prevents later success/result commit and future attempts.
- Disconnect without cancel leaves the job recoverable/running according to policy.
- Saturation returns controlled busy state while `/healthz` and reads respond.
- Restart recovers safe work and preserves `indeterminate` remote outcomes without duplicate calls.

**Merge gate:** concurrent workers execute one lease once; cancelled jobs can never become
succeeded; progress regressions are zero; restart loses zero completed jobs and silently duplicates
zero ambiguous sends.

**Out:** migrating Ask (S13B) or other workflows (S13C); conversation schema (S14A).

**Copy-ready GLM instruction**

> Implement only S13A after S09B+S11. Add the worker ADR/migration and bounded generic
> enqueue/status/explicit-cancel runner with recovery/backpressure. Use a synthetic task; do not
> migrate product workflows, equate disconnect with cancellation, or add conversations.

### S14A — Add conversation/message schema and repositories

**Objective:** establish project/scoped ordered chat persistence before Ask is moved to the runner.

**In scope**

- Add ADR-050 for local message retention/deletion, deterministic context truncation, frozen
  collection/mode, edit branching, source provenance, and project isolation.
- Add the reserved append-only migration for conversations, ordered typed messages/message parts,
  source refs, job/generation-result links, branch parent, states, and indexes.
- Give every user/assistant turn a durable action ID used in S09A job identity and as the
  `generation_results` retention owner; two conversations never share a replay artifact merely
  because their text matches.
- Complete messages persist locally until explicit deletion. Collection and mode are immutable for a
  conversation; a scope change or prior-message edit creates a branch/new conversation.
- Implement project-scoped repositories and deletion that removes conversation message content,
  source refs, and conversation-owned result artifacts, and tombstones the associated action/job
  replay contract, while retaining only content-free accounting provenance required by policy. A
  later identical prompt is a new action requiring a new S10 receipt/attempt.
- Do not fabricate or migrate historical Ask conversations.

**Required tests**

- Ordering/state/source links survive reload; another project cannot read or mutate by guessed ID.
- Delete cascades through message/source/content artifacts and is idempotent; another project cannot
  delete it; content is absent from every content query afterward.
- A deleted action cannot replay or auto-regenerate; an explicitly approved new turn with identical
  text uses a different action/job identity.
- Frozen collection/mode cannot mutate; branch lineage is explicit.
- Populated previous-schema migration preserves existing non-chat jobs/results.

**Merge gate:** cross-project reads/mutations/deletes are zero; deletion leaves zero
conversation-owned content/source/replayable-result artifacts; ordered reload equals committed
order; deleted-action replay/auto-regeneration is zero; DB integrity checks are clean.

**Out:** Ask runner/routes (S13B), history selection (S14B), visual work.

**Copy-ready GLM instruction**

> Implement only S14A after S04+S09B. Add the conversation privacy/retention ADR, reserved schema,
> project-scoped repositories, action-bound results, frozen scope, branching, and explicit deletion
> that tombstones replay. Do not migrate old Ask history, call providers, build routes, or use model
> summarization.

### S13B — Migrate Ask to the durable runner

**Objective:** confirmed Ask returns promptly, executes through S13A, and commits exactly one
source-bound turn.

**In scope**

- Convert confirmed Ask to enqueue one S09B/S13A job using an S10 receipt and create the pending
  S14A user/assistant turn state.
- Add project-scoped Ask status/result/explicit-cancel routes with HTMX polling and a no-JS status
  page. A disconnect alone does not cancel.
- Commit assistant content/sources only after the fenced result succeeds; failure/cancel/
  indeterminate states remain honest and retry is explicit.
- Preserve one-shot semantics in this card; contextual follow-ups are S14B.

**Required tests**

- Route response completes with a queued reference before an event-blocked fake provider is
  released.
- Double submit creates one turn/job/send; completion commits once.
- Explicit cancel prevents retries/result/message success; current in-flight call respects its
  deadline.
- Saturation and restart show controlled states without duplicate provider work.

**Merge gate:** HTTP enqueue returns before blocked work is released; duplicate submit outbound
calls equal one; cancelled/failed/indeterminate turns never render as succeeded; liveness remains
responsive under queue saturation.

**Out:** contextual multi-turn history (S14B); other workflows (S13C).

**Copy-ready GLM instruction**

> Implement only S13B after S10+S13A+S14A. Move confirmed Ask to the durable runner and persist one
> honest turn with status/cancel/retry. Prove the route returns before fake work is released. Do not
> add contextual history or migrate Socratic/formalization/proof/upload.

### S14B — Add contextual chat routes and bounded history

**Objective:** Explore supports safe follow-ups instead of unrelated one-shot questions.

**In scope**

- Add POST-only follow-up/branch/delete UI routes over S14A; prompts never appear in URLs/log
  fixtures.
- Build provider context with deterministic token/turn truncation only—no paid/model-generated
  summarization—and fresh S04 scoped retrieval per turn.
- Freeze collection/mode per conversation. Changing either starts/branches a conversation; it never
  mutates the existing history.
- Render/navigate history consistently across routes and bind citations to the exact assistant
  message/result.

**Required tests**

- Captured second-turn provider request has the exact bounded role order and current turn.
- Thread/project/collection canaries never cross; old excerpts cannot enter a branched scope.
- Deterministic truncation drops oldest eligible turns without losing current turn/provenance.
- POST-only prompt text appears zero times in URL, redirect, or access-log fields.
- Replay/cancel/reload does not duplicate messages; delete UI invokes S14A scoped deletion.

**Merge gate:** cross-thread/project/collection canaries are zero; captured history equals the
deterministic expected sequence; prompt URL/log occurrences are zero; double-submit sends one call.

**Out:** model summarization, autonomous tools, broad UI correctness (S15).

**Copy-ready GLM instruction**

> Implement only S14B after S13B+S14A. Add POST-only contextual follow-ups with deterministic
> truncation, fresh scoped retrieval, immutable conversation scope/branching, citations, and delete
> flow. Do not add summarization, model tools, or unrelated UI redesign.

### S13C — Migrate Socratic hints to the durable runner

**Objective:** hint generation no longer occupies an HTTP worker and preserves the N1–N4/guard state
machine under retry, cancellation, and restart.

**In scope**

- Move confirmed hint generation to S13A enqueue/status/explicit-cancel using S10 receipts and S09B
  execution.
- Define monotonic retrieval/generation/guard/persist progress and terminal fragments.
- Preserve existing disclosure guard, refusal, cached-turn, level, and unblock semantics.

**Required tests**

- Enqueue returns before event-blocked fake generation; one claim/send executes.
- Explicit cancel prevents later retries/turn success; restart preserves safe/indeterminate state.
- Guard failure/refusal/cached result and N1–N4 persistence remain byte-for-byte semantically
  equivalent.

**Merge gate:** route returns before blocked work release; duplicate sends and post-cancel
successful turns are zero; existing Socratic state/guard regression suite remains green.

**Out:** fixing the existing preview/N5 UI contract (S15); formalization/proof (S13D).

**Copy-ready GLM instruction**

> Implement only S13C after S10+S13A. Move Socratic hint generation to existing durable primitives
> with progress/cancel/restart tests while preserving every N1–N4 guard/refusal/cache/state
> invariant. Do not fix UI level calculation or touch formalization/ingestion.

### S13D — Migrate formalization and proof search

**Objective:** model generation and confined Lean iterations run durably without changing the
formalization state contract.

**In scope**

- Move interpretation/statement generation, elaboration, and proof search to S13A
  enqueue/status/explicit-cancel using S10 receipts, S08 deadlines, and S06 confined execution.
- Bind the configured maximum proof-search iterations, sends, retries, input units, and output units
  to S10's pre-reserved action ceiling. No iteration starts unless its worst-case billable attempts
  remain covered.
- Define monotonic per-step progress and source/evidence-bound terminal fragments.
- Preserve mandatory interpretation confirmation, session cost cap, compiler evidence, “Goals
  closed” wording, and the PR-5 schema with no `PROOF_*`.
- Explicit cancellation prevents future model/search iterations and persistence; active confined
  process trees are terminated/awaited according to S06.

**Required tests**

- Each route returns before event-blocked provider/compiler work; one fenced attempt executes.
- Cancel prevents later generation/evidence/source commit and leaves zero descendants.
- Restart preserves safe/indeterminate provider outcomes and exact compiler evidence linkage.
- Unicode-underestimated prompts and maximum-depth search cannot exceed the action/session cap;
  indeterminate attempts retain their worst-case reservation.
- Existing formalization/proof adversarial suite remains green.

**Merge gate:** migrated routes return before blocked work release; duplicate provider/compile
attempts, post-cancel commits, surviving descendants, evidence/source mismatches, and
action/session-cap overruns are zero.

**Out:** `PROOF_*` migration; Socratic (S13C); ingestion (S13E); UI redesign.

**Copy-ready GLM instruction**

> Implement only S13D after S06+S10+S13A. Move formalization/elaboration/proof search to durable
> execution with progress/cancel/restart evidence tests and S10's pre-reserved worst-case action
> ceiling across every bounded iteration/retry. Preserve PR-5 status semantics and “Goals closed”;
> do not add `PROOF_*` or touch Socratic/ingestion/UI.

### S13E — Migrate PDF ingestion to the durable runner

**Objective:** bounded/confined ingestion returns promptly, reports progress, and recovers staging
without changing ready-state guarantees.

**In scope**

- Move S12B parse/chunk/index/publish flow to S13A enqueue/status/explicit-cancel.
- Define monotonic receive/parse/chunk/index/publish progress and safe errors.
- Explicit cancel stops future stages, terminates/awaits parser work, and compensates/quarantines
  staging so nothing partial becomes ready.
- Restart reconciles staging and never publishes duplicate content.

**Required tests**

- Upload enqueue returns before event-blocked parser/index work.
- Cancel at every stage leaves zero ready partial documents/chunks and no abandoned temp files.
- Restart resumes/reconciles idempotently; duplicate submission publishes once.
- Health/read routes remain responsive under saturated ingestion workers.

**Merge gate:** route returns before blocked work release; ready partial/orphan/temp counts after
cancel/restart are zero; duplicate publication count is zero; liveness remains responsive.

**Out:** OCR/bulk import; Socratic (S13C); formalization/proof (S13D); broad UI correction (S15).

**Copy-ready GLM instruction**

> Implement only S13E after S12B+S13A. Move staged confined ingestion to durable execution with
> per-stage progress/cancel/restart tests and no ready partial state. Do not add OCR or touch
> Socratic/formalization/chat/UI.

### S15 — Correct workflow and UI contracts

**Objective:** every visible control and label drives and describes the real runtime behavior.

**In scope**

- Make private opt-in repopulate the picker and preserve scope safely.
- Use one canonical Socratic next-level function for preview and execution; hide/disable after N4.
- Display the actual task model and actual fallback capability; wire editable controls or label them
  read-only.
- Supply recent conversations globally and correct active model chips.
- Ensure send/Enter/double-click uses one S09B idempotency key and the selected mode/collection.
- Preserve no-JS support for core Ask, Socratic, formalization, preview/confirm, conversation
  navigation, and PDF upload forms. Inspector/off-canvas enhancements may require JS but must not
  change the submitted task/mode/scope.

**Required tests**

- Browser tests for private picker, N1–N4/guard failure/refusal, model/cost labels, file picker,
  progress/cancel actions, sidebar history, selected mode, and duplicate submission.
- Every advertised control changes the captured request/state exactly as its label says.
- No-JS fallback completes supported flows without silently changing mode or scope.

**Merge gate:** every advertised control changes the captured request/state exactly once; invalid
N5 actions and false fallback/model/cost labels are zero; supported no-JS flows preserve mode/scope.

**Out:** Markdown/rendering, mobile layout, focus/accessibility (S16); new product capabilities.

**Copy-ready GLM instruction**

> Implement only S15 after the underlying contracts are merged. Repair picker, Socratic levels,
> runtime-truthful labels, global history, selected mode/scope, and duplicate-submit behavior. Use
> browser coverage. Do not redesign rendering/layout or introduce new model/proof features.

### S16 — Make rendering, mobile, and accessibility production-ready

**Objective:** long mathematical conversations remain readable and operable offline with keyboard,
screen reader, touch, and narrow viewports.

**In scope**

- Add ADR-051 for renderer/browser-test dependencies and the content boundary. Model output may
  render through a
  raw-HTML-disabled Markdown pipeline plus an approved sanitizer; retrieved paper text remains
  escaped plain text unless an explicit future contract says otherwise.
- Preserve paragraphs, lists, local math, code, Lean blocks, and source citations while forbidding
  executable HTML, event handlers, remote images/resources, `javascript:`/unsafe URL schemes, and
  browser-tracking loads.
- Add honest loading/progress/cancel/retry states from S13B/S13C/S13D/S13E without hiding terminal
  errors.
- Add `inert`, focus movement/restoration, focus trapping where appropriate, `aria-expanded`, live
  progress announcements, and accessible names/status.
- Add responsive table wrappers, unclipped narrow layouts, touch targets, and tested 390px/desktop
  behavior.
- Keep math rendering fully offline and avoid whole-document rescans after partial swaps.

**Required tests**

- Browser tests cover Markdown/math/code escaping, long content, and progress/cancel/error
  announcement for Ask, Socratic, formalization/proof, and ingestion, plus off-canvas focus,
  keyboard-only navigation, touch file flow, and mobile/desktop overflow.
- Axe (or equivalent) reports no serious/critical violations on primary screens.
- No unexpected remote network request or browser console error occurs during the primary suite.
- Hostile fixtures include script/event tags, unsafe URLs, SVG/MathML edges, malformed Markdown, and
  hostile code fences; model content cannot execute, and retrieved text stays text.

**Merge gate:** serious/critical accessibility violations, unexpected external requests, console
errors, page-level horizontal overflow, executable hostile fixtures, and unsafe accepted URLs are
all zero at desktop and 390px.

**Out:** design-system replacement, new product features, performance-query work (S17).

**Copy-ready GLM instruction**

> Implement only S16. Add safe rich math/Markdown rendering, truthful async states for every durable
> workflow, offline assets, and keyboard/screen-reader/mobile accessibility. Use Playwright plus
> axe and hostile rendering fixtures. Do not change backend workflow semantics or replace the
> visual design system.

## 8. Block F — scale and final release gate

### S17 — Remove full scans and add performance budgets

**Objective:** latency grows with requested page/result size, not the total corpus/session/job count.

**In scope**

- Replace Chroma-wide `list_papers()` aggregation with canonical source-document queries.
- Add scoped pagination and required indexes for papers, sessions, jobs, turns, and telemetry.
- Replace all-job metadata scans and N+1 hydration with targeted repository queries/batches.
- Embed a fusion query once per compatible model/index and guard lazy model initialization.
- Bound prompt/context size before provider serialization.
- Add representative scale fixtures and a repeatable benchmark command; avoid brittle absolute
  microbenchmarks in normal CI.

**Required tests and budgets**

- Required CI uses 1k/10k deterministic fixtures; 100k and p50/p95 timing run in a separate
  calibrated benchmark job.
- List page size is at most 50 and uses stable pagination.
- SQL query count at 10k rows is at most query count at 10 rows plus one; no N+1 growth.
- List routes make zero Chroma full-collection `.get()` calls.
- Response rows/bytes and provider context tokens/bytes stay at or below configured hard limits.
- Retrieval produces identical ranked IDs within the defined algorithm while avoiding full scans.
- A separate performance report records p50/p95, memory, and cold/warm behavior; timing thresholds
  become blocking only after a baseline is reviewed.

**Merge gate:** page size ≤50; query growth at 10k ≤ baseline+1; Chroma full scans from list routes
=0; N+1 growth=0; response/context caps are never exceeded; required 1k/10k contracts pass.

**Out:** distributed vector database or speculative caching without invalidation.

**Copy-ready GLM instruction**

> Implement only S17 after S04+S07+S13C+S13D+S13E+S14B. Replace full scans/N+1 work with scoped
> indexed queries, pagination, batched hydration, bounded context, and measurable performance
> budgets. Preserve retrieval semantics and report before/after evidence; do not change ranking to
> make benchmarks pass.

## 9. Explicitly deferred

The stabilization program does not authorize:

- the product PR-6 `PROOF_GENERATED → PROOF_COMPILED → PROOF_AUDITED → PROOF_VERIFIED` migration;
- authentication, multi-user/LAN hosting, or authorization roles;
- OCR, external paper discovery, MCP, autonomous model tools, or model-written host actions;
- distributed workers/Redis, a remote Chroma server, or a database replacement;
- a real multi-model fallback engine (the existing UI must become truthful first);
- reconstructing historical Ask conversations or inferring missing historical proof evidence.

## 10. Release exit gate

The stabilization program is complete only when all of the following are true:

1. Mixed-visibility, cross-project retrieval tests prove no source text crosses scope or reaches an
   unauthorized provider payload.
2. Real Lean execution is available only through the confined backend; host fallback is impossible;
   missing/malformed proof audit evidence is rejected.
3. Concurrency stress tests produce no SQLite transaction corruption; identical concurrent requests
   for the same project, action, canonical input, and idempotency key execute once without sharing
   results across retention owners.
4. Provider attempts, deadlines, queue concurrency, body/PDF sizes, parser/compiler resources, and
   context sizes all have enforced upper bounds.
5. Cost/consent approval is source-bound, expiring, single-use, and transactionally capped by a
   conservative ceiling covering every potentially billable send/retry/iteration.
6. Browser Host/Origin/CSRF/CSP/offline-asset tests and atomic upload failure-injection tests pass.
   Untrusted PDFs enter only through the bounded, confined, all-or-nothing ingestion pipeline.
7. Long work exposes progress/cancel, real conversations persist safely, and primary desktop/mobile/
   keyboard flows pass browser and accessibility tests.
8. Full suite, mypy, Ruff, dependency audit policy, migration tests, and current-head CI are green.
9. The forensic suite is retained with only bounded, non-destructive canary escape probes: no live
   secrets, external targets, fork bombs, destructive writes, or provider spend.

## 11. Review handoff template for every GLM PR

```markdown
## Stabilization card
Sxx — <title>

## Defect reproduced
<test name + observed pre-fix behavior>

## Root cause
<specific boundary/invariant>

## Change
<bounded implementation>

## Non-goals
<explicit later cards not pulled into this PR>

## Compatibility / migration / rollback
<empty + populated DB, legacy index, operator action>

## Evidence
- targeted tests:
- full pytest:
- mypy:
- ruff check:
- ruff format --check:
- current-head CI run:

## Remaining risk
<what stays disabled or is deferred>
```
