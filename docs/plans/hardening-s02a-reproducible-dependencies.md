# S02A — Reproducible dependencies and advisory CI (per-card plan)

Card: `docs/plans/forensic-remediation-roadmap.md` → S02A.
Branch: `chore/s02a-reproducible-dependencies` off `main` at `cb55fe6` (the PR #14
merge, verified live before branching — `gh pr view 14` reported `MERGED`).

## Entry gate

| Requirement | State |
|---|---|
| Roadmap plan merged (PR #11) | done — `497c940` |
| S02A functional dependency | roadmap lists only "plan merged"; S01/S02B are *parallel-capable*, not prerequisites |
| Owner directive to implement S02A only | issued (see engineer trace T031) |
| Base is latest green `main` | `cb55fe6`, S01 merged, CI green on that head |

Branch type is `chore/` per the trace protocol §1.2 ("tooling/docs/meta"): S02A
changes dependency management and CI only. No runtime behaviour changes.

## Objective

Local and CI installs resolve **one reviewed dependency graph**, and advisory
policy is machine-verifiable rather than a matter of memory.

## The defect, stated precisely

`pyproject.toml` declares every dependency as an open lower bound (`ruff>=0.5`,
`mypy>=1.11`, `chromadb>=0.5`, …) with **no lock file tracked**. Two consequences,
both already observed in this repository rather than hypothesised:

1. **Version drift between local and CI.** During PR #7, CI's `pip install`
   pulled ruff **0.16.0** while the engineer's venv held **0.15.22**; the two
   disagreed on Markdown Python-block formatting, so a locally-clean
   `ruff format --check .` failed CI. Recorded in trace T004 (misdiagnosed as
   "preview mode") and corrected in T007/T008 (root cause: unpinned drift). The
   §3 "version-drift caveat" that exists today is a *documentation workaround*
   for a defect S02A is meant to remove.
2. **Unreviewable supply chain.** With no resolved graph, the transitive set
   installed today is unknown and unpinned, so "which advisories apply to us"
   has no verifiable answer, and no SBOM can be generated from a stable input.

ADR-011 already claims dependencies are pinned. The roadmap's "Existing authority
and documented drift" section names this contradiction explicitly. S02A restores
the stated invariant; it does not invent a new one.

## Boundaries touched

- `pyproject.toml` — dev/runtime declarations (bounds only; **no** opportunistic
  upgrades without compatibility evidence, per the card's Out list).
- New `requirements/` lock artifacts + input file.
- `.github/workflows/ci.yml` — lock check, frozen install, `pip check`, advisory
  scan, SBOM.
- New `security/advisory-exceptions.yaml` + its validator and tests.
- New `docs/adr/ADR-041-dependency-locking.md`.
- New tests under `tests/`.

Explicitly **not** touched: application source behaviour, paths, permissions,
runtime features.

## Design

### 1. ADR-041 — lock mechanism

**Decision: pip-tools (`pip-compile`) producing fully-pinned requirements with
`--generate-hashes`, installed via `pip install --require-hashes`.**

ADR-041 **confirms and does not supersede** ADR-001: the build backend stays
setuptools, the packaging model stays `pyproject.toml`, the install path stays
pip, and uv/poetry remain rejected.

The honest tension to record in the ADR: ADR-001's stated rationale for rejecting
uv/poetry is *"one fewer tool for agents and CI"*, and pip-tools is a tool. The
argument for accepting it anyway is that it is a **dev-time resolver whose output
is a plain requirements file** — CI and local bootstrap install with stock `pip`
and need pip-tools only to *regenerate* the lock. A `uv.lock`/`poetry.lock` would
require its installer at every install site; a hashed requirements file does not.
This is a narrowing of ADR-001's rationale, so it needs owner review, which is why
it is an ADR rather than an implementation detail.

Rejected alternatives to record: `pip freeze` (no hashes, captures the ambient
environment rather than resolving declarations, so it cannot detect drift from
`pyproject.toml`); `uv`/`poetry` (excluded by ADR-001 absent owner-reviewed
supersession); hash-free `pip-compile` (weaker than the format supports, and the
card asks for hashes where supported).

ADR-041 must name the exact commands, because the card requires it:

- **lock/check:** `pip-compile --generate-hashes --strip-extras --output-file requirements/<env>.txt pyproject.toml` run with `--quiet --dry-run` compared against the committed file
- **frozen install:** `pip install --require-hashes --no-deps -r requirements/<env>.txt` followed by `pip install --no-deps -e .`

### 2. Platform strategy — the main design risk

`--generate-hashes` resolves for the interpreter and platform it runs on. This
repository already has documented macOS/Linux divergence (the Linux-only
`RLIMIT_AS` skip; the `.venv` here is macOS-built and unusable on Linux), and
`chromadb`/`torch` ship platform-specific wheels. A single lock compiled on macOS
can therefore fail to install on CI's `ubuntu-latest`, and the reverse.

Plan: commit **two locks generated from the same declarations** —
`requirements/linux-py312.txt` (authoritative for CI) and
`requirements/macos-py312.txt` (local bootstrap) — and have the lock-check test
assert **both** are consistent with `pyproject.toml`. A single lock is preferable
in principle but cannot honestly satisfy "local bootstrap and CI use the same
frozen install" across these two platforms; two locks from one input keeps the
*declarations* single-sourced, which is the property that actually prevents drift.

`[FOR SOL]` If you would rather have one Linux-only lock and require local
development inside a container, say so — that is a stricter and simpler answer,
at the cost of the documented `python -m venv` bootstrap in ADR-001.

### 3. Tool pinning

`ruff`, `mypy`, `pytest`, `pip-audit`, `cyclonedx-py`, `pip-tools` and the
remaining dev set move from open lower bounds to exact `==` pins in the dev
extra, and are consequently pinned in the lock. A test asserts the ruff/mypy/
pytest versions CI resolves equal the declared pins, so the PR #7 class of
failure becomes a red test rather than a surprise in a required check.

### 4. Advisory scanning, SBOM, exceptions

- **Scanner:** `pip-audit` (PyPA; stays inside the pip ecosystem).
- **SBOM:** `cyclonedx-py` emitting CycloneDX JSON **from the frozen
  environment**, not from the declarations, so it describes what is actually
  installed.
- **Exceptions:** `security/advisory-exceptions.yaml`. Every entry requires
  exactly: `id` (one exact advisory identifier), `rationale`, `invariant`,
  `owner`, `expires` (ISO-8601 date). A validator rejects any entry that is
  expired, uses a wildcard/pattern id, omits an owner, or omits a rationale or
  invariant — and CI fails on rejection.

### 5. CVE-2026-45829 — conditional, with a test that keeps it honest

Recorded as an exception whose `invariant` is *"Chroma is reachable only via
embedded `PersistentClient`; no server/HTTP client or API is imported or
started."* An architecture test enforces that invariant against `src/`: no import
or attribute use of `chromadb.HttpClient`, `chromadb.AsyncHttpClient`,
`chromadb.Server`, `chromadb.app`, `chromadb.api.fastapi`, `uvicorn`-hosted Chroma
entry points, or `chroma run`.

The point of the pairing: if a later card introduces the server API, the
architecture test fails, so the exception cannot silently outlive its premise.
An expiry date alone would not catch that — the code can change long before the
date does.

## Required tests

| # | Test | Proves |
|---|---|---|
| 1 | lock check passes on the committed lock | declarations and lock agree |
| 2 | **changed declaration invalidates the lock** — mutate a bound in a temp copy of `pyproject.toml`, re-run the check, expect failure | drift is *detected*, not merely documented |
| 3 | frozen clean install succeeds in CI | the lock is installable |
| 4 | `pip check` on the frozen environment | no broken/conflicting requirements |
| 5 | advisory scan runs against the frozen environment | policy is evaluated on reality |
| 6 | tool versions match declared pins | the PR #7 drift class is caught |
| 7 | exception validator rejects **expired** entries | no zombie exceptions |
| 8 | rejects **wildcard** ids (`*`, `CVE-*`, `GHSA-*`) | no blanket suppression |
| 9 | rejects **ownerless** entries | every exception is attributable |
| 10 | rejects **rationale-free** (and invariant-free) entries | no unexplained suppression |
| 11 | architecture test: Chroma server/API not imported or started | CVE-2026-45829's premise holds |

Tests 7–10 are table-driven over deliberately malformed fixtures, and each asserts
the *specific* rejection reason — not merely "raises" — so a validator that
rejected everything for the wrong reason would still fail.

Marked `security_regression` where they guard a boundary (7–11), so they run in
the S01-established required CI group.

## CI additions

Explicit, named steps so a missing check cannot hide (the S01 workflow-contract
test is extended to cover them):

1. lock check (fails on drift)
2. frozen install (`--require-hashes`)
3. `pip check`
4. advisory scan with exception policy applied
5. SBOM generation + upload as a build artifact
6. existing full pytest, security/concurrency groups, ruff check, ruff format, mypy

## Non-goals

- No opportunistic dependency upgrades without compatibility evidence.
- No path or permission changes (S02B).
- No S02B+ work of any kind.
- No change to how `.env` is loaded; tests never read the owner's real `.env`,
  secrets, or corpus, and secret values never enter logs, errors, or artifacts.

## Milestones

1. **M1** — this plan + ADR-041 (review-visible before code).
2. **M2** — failing tests reproducing drift (test 2 red against today's tree).
3. **M3** — lock artifacts + bootstrap/CI frozen install; M2 goes green.
4. **M4** — tool pins + version-match test.
5. **M5** — advisory scan, SBOM, exception schema/validator + tests 7–10.
6. **M6** — Chroma architecture test + CVE-2026-45829 exception entry.
7. **M7** — full gate (`pip check`, advisory scan, pytest, mypy, ruff, format),
   then push and open one PR **after CI is green on its live head**.

## Delivery status

Appended rather than rewritten, so the plan as reviewed stays legible next to what
was actually built. Trace entries T031/T032 carry the narrative.

| Milestone | State | Artefacts |
|---|---|---|
| M1 | done | this plan, `docs/adr/ADR-041-dependency-locking.md` |
| M2 | done, committed red | `tools/lockfile.py`, `tests/test_dependency_lock.py` — 14 failed / 2 passed as predicted |
| M3 | done except the Linux lock | `requirements/macos-py312.txt` (159 pins, all hashed), `tools/regen_lock.py`, `.github/workflows/lockfile.yml`, README bootstrap |
| M4 | done | exact pins for runtime **and** dev tooling in `pyproject.toml` |
| M5 | done | `security/advisory-exceptions.yaml`, `tools/advisories.py`, `tests/test_advisory_exceptions.py`, CI `advisory-scan` + `sbom` steps |
| M6 | done | `tests/test_chroma_embedded_only.py`, CVE-2026-45829 entry bound to `chroma-embedded-only` |
| M7 | in progress | CI steps wired, `tests/test_s02a_ci_contract.py`; awaits live-head CI |

Two design decisions changed during delivery, both because the first version was
wrong in a way only execution revealed:

- **Runtime dependencies are now pinned exactly, not lower-bounded.** The first
  generated lock silently upgraded five runtime packages (anthropic, openai,
  fastapi, uvicorn, sentence-transformers). Open bounds do not merely *permit*
  drift, they *cause* it at lock time, because the resolver correctly takes the
  newest satisfying release. Freezing that would have shipped a provider-SDK
  upgrade inside this card, hidden in a diff of hashes.
- **`--allow-unsafe` is required.** pip-tools omits pip/setuptools by default, but
  `pip --require-hashes` *rejects* an install whose build requirements are
  unpinned. The lock would have satisfied every static invariant while being
  uninstallable — which is why `lockfile.yml` now installs the lock into a clean
  venv rather than only inspecting it.

The Linux lock is generated by `lockfile.yml` on `ubuntu-latest`/py3.12 — the same
image the required job installs it on — rather than on a laptop via Docker. It
runs on `workflow_dispatch` and on pull requests that touch dependency-declaring
paths, and uploads the resolved lock even on failure, so a stale-lock failure
hands the author the corrected file instead of only a complaint.

## Compatibility, migration, rollback

- **Bootstrap change:** `pip install -e ".[dev]"` becomes lock-based install +
  editable install. ADR-001's venv flow is preserved; the README/runbook update
  is part of M3.
- **Rollback:** revert the branch. Nothing in the application imports the lock,
  so removal restores the previous (drifting) behaviour with no data or schema
  implications.
- **Known risk:** the lock must be regenerated whenever declarations change; the
  lock-check step is what makes forgetting that a CI failure rather than silent
  drift.

## Verification constraint (recorded honestly)

Lock generation requires Python 3.12 with PyPI access. The engineer's sandbox has
Python 3.10 only, so **`pip-compile` must be run on the owner's macOS host and/or
in CI**; the resulting artifacts are reviewed here but cannot be produced here.
Any claim that the lock installs cleanly must come from an actual run, not from
inspection — see trace T029/T030 for two prior cycles where asserting unexecuted
behaviour produced defects.
