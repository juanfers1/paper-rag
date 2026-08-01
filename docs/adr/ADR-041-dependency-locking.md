# ADR-041 — Dependency locking and advisory policy

Status: proposed (S02A)

## Context

ADR-011 states dependencies are pinned. They are not: `pyproject.toml` declares
open lower bounds (`ruff>=0.5`, `chromadb>=0.5`, …) and no lock is tracked. The
consequences are observed, not theoretical — during PR #7 CI resolved ruff 0.16.0
against a local 0.15.22, and a locally-clean `ruff format --check .` failed the
required check (trace T004/T007/T008). Without a resolved graph there is also no
stable input for advisory review or an SBOM.

## Decision

Lock with **pip-tools (`pip-compile`) producing fully-pinned requirements files
with `--generate-hashes`**, installed with stock `pip --require-hashes`.

This ADR **confirms ADR-001 and does not supersede it**: setuptools remains the
build backend, `pyproject.toml` remains the packaging model, the install path
remains pip, and uv and poetry remain rejected.

### Exact commands (required by the S02A card)

Lock / check:

```
pip-compile --generate-hashes --strip-extras \
  --output-file requirements/<env>.txt pyproject.toml
```

CI checks the committed lock is current by regenerating and diffing; any
difference fails the step.

Frozen install:

```
pip install --require-hashes --no-deps -r requirements/<env>.txt
pip install --no-deps -e .
```

Both commands run in CI, and the same frozen install is the documented local
bootstrap.

## Rationale, including the tension with ADR-001

ADR-001 rejected uv/poetry for a stated reason: *"one fewer tool for agents and
CI."* pip-tools is a tool, so that rationale deserves a direct answer rather than
silent erosion.

The distinction is **where the tool is required**. `uv.lock` and `poetry.lock` are
consumed by their own installers, so every install site — CI, each developer, any
future container — must have that tool. `pip-compile`'s output is a plain
requirements file with hashes: installs use stock pip, and pip-tools is needed
only when *regenerating* the lock, which is a deliberate, reviewed act. The number
of tools required to install the project stays exactly where ADR-001 put it.

This is a narrowing of ADR-001's rationale rather than a reversal of its decision,
which is why it is recorded here for owner review instead of being treated as an
implementation detail.

## Alternatives rejected

- **`pip freeze`** — captures the ambient environment rather than resolving the
  declarations, so it cannot detect that an installed tree has drifted from
  `pyproject.toml`; and it emits no hashes.
- **uv / poetry** — excluded by ADR-001; adopting either needs an explicit,
  owner-reviewed supersession of that ADR, which this card was told not to assume.
- **`pip-compile` without `--generate-hashes`** — weaker than the format supports;
  the card asks for hashes where available.

## Platform scope

`--generate-hashes` resolves per interpreter and platform, and this project ships
platform-specific wheels (chromadb, torch via sentence-transformers) with already
documented macOS/Linux divergence. Two locks are therefore generated **from the
same declarations**: `requirements/linux-py312.txt` (authoritative for CI) and
`requirements/macos-py312.txt` (local bootstrap). The declarations stay
single-sourced in `pyproject.toml`, which is the property that prevents drift; the
lock check validates both.

## Advisory policy

- Scanner: `pip-audit`, run against the frozen environment.
- SBOM: CycloneDX JSON generated from the frozen environment, published as a CI
  artifact.
- Exceptions live in `security/advisory-exceptions.yaml`. Each entry requires an
  exact advisory `id`, a `rationale`, the `invariant` that makes it conditional,
  an `owner`, and an `expires` date. Expired, wildcard, ownerless, rationale-free,
  or invariant-free entries fail CI.
- CVE-2026-45829 is accepted **conditionally**, valid only while Chroma is
  reachable solely through the embedded `PersistentClient`. An architecture test
  proves the server/HTTP API is neither imported nor started, so the exception
  cannot outlive its premise between expiry dates.

## Consequences

- Changing a dependency declaration without regenerating the lock fails CI.
- The §3 "version-drift caveat" in the engineer trace becomes obsolete once local
  and CI resolve the same pinned tool versions.
- Regenerating the lock requires Python 3.12 with PyPI access.
