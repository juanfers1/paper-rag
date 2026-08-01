# S02B — Canonical paths and private local storage (per-card plan)

Status: DRAFT — written 2026-08-01 in the Cowork sandbox against `main` = `cb55fe6`; code
references verified by reading, not by running (see Verification constraint). Untracked until the
owner opens the S02B branch.

## Entry gate

- The umbrella roadmap (`forensic-remediation-roadmap.md`) is merged; S02B depends only on that.
- May be developed in parallel with S02A on a separate branch from `main`; S02B carries no
  migration and no dependency on the lockfiles. If S02A merges first, rebase and rerun the gate.
- Branch: `fix/s02b-canonical-paths`, from latest green `main`.

## Objective

Application-owned files resolve identically regardless of process CWD, and locally created
sensitive files are readable by their owner only. Restores ADR-003/ADR-004 assumptions; the
roadmap reserves no new ADR for this card — it is restoration of an existing invariant.

## The defect, stated precisely (code evidence; corrected during implementation)

1. **Per-consumer, advisory path resolution.** Three independent resolvers existed:
   `Runtime.path` (cli.py:186), `gui/app.py::_resolve_path`, and nothing at all in
   `gui/views/browse.py:141`, which read `deps.config.paths.raw_pdfs` raw — so the GUI upload
   target was CWD-dependent. Nothing prevented future consumers from bypassing resolution,
   because `PathsConfig` (config/schema.py:194) hands out unresolved relative `Path`s.
   *Correction to the first draft of this plan:* a missing `config.yaml` already fails closed
   (`AppConfig.load` raises `ConfigError` before any bootstrap — verified red-test); the
   "silent second data tree" scenario requires a stray `config.yaml` in the wrong CWD. The
   fail-loud discovery check is kept as hardening plus a regression test, not as the headline
   defect.
2. **`config_hash` constraint (discovered).** `config_hash = stable_hash(model_dump())`
   includes `paths`, so resolution must never mutate the model — otherwise hashes and
   idempotency keys become machine-dependent. Resolution therefore lives in a pydantic
   `PrivateAttr` config root (excluded from dumps) plus a `resolved_paths` property; a test
   pins hash equality across two checkout locations.
3. **No permission handling exists.** `grep -rn 'chmod\|0o600\|0o700\|umask' src/` returns
   nothing. Under the default umask 022, the SQLite DB (and its `-wal`/`-shm` sidecars), the
   chroma tree, golden exports, and reports are created group/other-readable. `.env` is
   owner-created, but nothing warns when it is world-readable.

## Boundaries touched

`config/` (loader/schema: resolution at load time), `cli.py` (`Runtime`, config discovery
failure mode, new `storage` commands), `db/database.py` (private file creation), `gui/deps.py` /
`gui/views/browse.py` (consume resolved paths only). Nothing in providers, retrieval,
formalization engines, or migrations.

## Design

### 1. Resolve once, at config load

`AppConfig.load` gains a mandatory anchor: the resolved config file's parent directory. It
returns a config whose `paths.*` are **already absolute** (relative entries joined to the
anchor; absolute entries honored as owner-supplied external paths). `PathsConfig` keeps
accepting relative values in YAML — resolution happens in the loader, so no config file changes.
`Runtime.path` becomes a thin assert-absolute passthrough retained for compatibility;
`browse.py:141` switches to the resolved value. A regression test walks `src/` and asserts no
module joins `config.paths` values to CWD (the S02A workflow-contract style: structural, not
behavioral).

### 2. Config discovery fails closed

If the `--config` default is used and `./config.yaml` does not exist, exit with the attempted
absolute path and a hint (`--config /path/to/config.yaml`) — never proceed to bootstrap. An
explicit `--config` that does not exist errors identically. No search-parent-directories magic:
predictable failure over clever discovery.

### 3. Private creation modes

New `config/storage.py` helpers, used at every creation site of application-owned files:

- `ensure_private_dir(p)` — `mkdir(mode=0o700)`; if pre-existing, owned by us, and looser,
  tighten to 0o700.
- `open_private(p)` — `os.open(..., 0o600)`-backed creation so the mode is atomic with
  creation (umask-proof), used for the DB before SQLite first connects (sidecars inherit the
  DB's mode), golden/review exports, and report files.

External paths are never touched: anything absolute in YAML (e.g.
`formalization.lean_project_dir`, an absolute `paths.raw_pdfs`) is recorded as external and
exempt from chmod/tightening — matching the card's "do not silently chmod an external Lean
project or operator-supplied source PDF".

### 3b. Audit bypass for the remediation commands (added during implementation)

The startup audit refuses on group/other-writable sensitive files — which would also block
`storage migrate-permissions`, the very command that fixes them. The two `storage` commands
therefore set `Runtime.skip_storage_audit` and are the only paths that may bypass the gate.

### 4. Audit: warn vs refuse

At `Runtime`/GUI startup, audit `.env`, the DB, and the data dirs (stat only — contents are
never read for auditing and never printed):

- **Refuse** (fail closed, named path + observed mode only): foreign ownership, or
  world/group-**writable** sensitive file.
- **Warn once** per process: group/other-**readable** — with the exact remedy command below.

### 5. Operator migration

`paper-rag storage audit` (report modes, exit 1 on refusal-class findings) and
`paper-rag storage migrate-permissions [--dry-run]` (tighten dirs to 0700, files to 0600, inside
the application-owned data root only; dry-run prints planned `chmod`s; apply re-stats and
reports). A short runbook `docs/runbooks/s02b-storage-migration.md` covers backup-first, dry-run,
apply, verify. Output shows paths and modes, never file contents.

## Required tests (write first, red before code)

1. **CWD independence:** build a tmp project tree; run path resolution from two different CWDs;
   the resolved `paths` snapshots are byte-identical (roadmap-required test).
2. **No-second-bootstrap:** invoking a CLI command from an empty CWD with the defaulted config
   exits nonzero and creates zero files (asserts the directory is untouched).
3. **Umask-proof creation:** under `os.umask(0o022)`, fresh DB/dirs/exports have no
   group/other bits (roadmap-required).
4. **Audit matrix:** fixture files (never the real `.env`) at 0644 → warning with remedy, no
   contents in the message; 0666 or foreign-owner (simulated via monkeypatched `stat`) →
   refusal; 0600 → silent.
5. **Migration:** dry-run mutates nothing (mode + content hashes unchanged); apply tightens
   app-owned files, preserves content hashes, and leaves an external absolute-path fixture's
   mode untouched (roadmap-required).
6. **Structural:** no `config.paths` consumer outside the loader/`Runtime` performs its own
   joining; `browse.py` uses the resolved path.
7. Windows/exotic-FS: `chmod` semantics are POSIX; tests skip cleanly off-POSIX with an explicit
   marker — but the skip may not hide a POSIX failure (no `skipif` on Linux/macOS CI).

### 6. Re-review hardening (Sol, PR #16)

Four P1 gaps closed red-first: canonical (``resolve(strict=True)``) containment with symlink
exclusion at both the walk and the chmod site; atomic replace-into-place private writes (loose
files end 0600, symlink targets untouched); ``resolved_lean_project_dir`` as the single Lean
resolver for CLI and GUI (``Runtime.path`` deleted); per-ancestor 0700 creation and private
writes for reports, review exports, and golden migration outputs.

## Non-goals

Dependency policy (S02A), container mounts and Lean confinement (S06), upload staging (S12A),
multi-user ownership models, config-search-path features, any migration-numbered schema change.

## Milestones

- **M1:** this plan merged in the PR's first commit; failing tests 1–5 land red.
- **M2:** loader-anchored resolution + fail-closed discovery (tests 1, 2, 6 green).
- **M3:** private creation modes (test 3 green).
- **M4:** audit + `storage audit`/`migrate-permissions` + runbook (tests 4, 5 green).
- **M5:** full gate on 3.12 (`pytest`, `mypy src/paper_rag`, `ruff check .`,
  `ruff format --check .`), PR body per roadmap §11, trace entry appended.

## Compatibility, migration, rollback

No schema migration. Behavior change: commands run from a wrong CWD now fail loudly instead of
silently bootstrapping — this is the fix, documented in the PR body. Existing loose-mode files
keep working (warn-level) until the operator runs `migrate-permissions`; refusal-class findings
(world-writable/foreign-owned) block by design. Rollback is a revert; no data transformation
occurs outside the explicit, dry-runnable `migrate-permissions`.

## Verification constraint (recorded honestly)

Implemented and executed in the Cowork sandbox on Python 3.12.13 (owner-supplied
standalone build, aarch64) with a fresh-resolved dependency set — **not** the frozen lock, and
without `sentence-transformers`/torch (lazily imported; not needed by these tests). Evidence so
far: the 11 S02B tests are red on `main` (9 failures; 2 pass because missing-config already
failed closed and the new helper module is self-consistent) and green on the branch;
`test_config`, `test_db`, `test_cli`, `test_s01_containment` pass; repo-wide Ruff
check/format clean at the pinned 0.15.22. The owner must still run the full gate — complete
pytest suite, mypy, Ruff — on the frozen 3.12 install before review, per roadmap §1 rule 7.
