"""Static CI contract for the S02A reproducibility steps (ADR-041).

Same reasoning as ``test_ci_workflow_contract.py``, applied to a different set of
steps. Sol's amendment 5 on S01: *a check that only observes runtime state cannot
notice that the step producing that state was deleted.* A frozen install is worth
nothing if someone can quietly replace it with a resolving one and see green.

So this module parses the workflow files **as data** and asserts the S02A steps
exist, in the right order, running the right commands. It carries no pytest
marker, so it runs in the unconditional full-suite step and cannot be removed by
deleting a marked group.

The load-bearing test here is the last one:
``test_no_step_performs_an_unfrozen_install``. Every other assertion says "the
right thing is present"; that one says "the wrong thing is absent", which is what
actually stops a stale-lock failure from being 'fixed' by reintroducing
``pip install -e '.[dev]'``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
CI_PATH = WORKFLOWS / "ci.yml"
LOCK_PATH = WORKFLOWS / "lockfile.yml"

LOCK_ID = "linux-py312"
LOCK_REQUIREMENTS = f"requirements/{LOCK_ID}.txt"


def _steps(path: Path, job: str) -> list[dict[str, Any]]:
    assert path.is_file(), f"workflow missing at {path}"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict), f"{path.name} did not parse as a mapping"
    jobs = document.get("jobs") or {}
    assert job in jobs, f"{path.name} must define a {job!r} job"
    steps = jobs[job].get("steps") or []
    assert isinstance(steps, list) and steps, f"{path.name}:{job} must define steps"
    return [step for step in steps if isinstance(step, dict)]


def _ci_steps() -> list[dict[str, Any]]:
    return _steps(CI_PATH, "test")


def _named(steps: list[dict[str, Any]], name: str) -> dict[str, Any]:
    matches = [step for step in steps if step.get("name") == name]
    assert len(matches) == 1, (
        f"expected exactly one step named {name!r}; found {len(matches)}. The S02A "
        "reproducibility guarantee depends on this step existing exactly once."
    )
    return matches[0]


def _index_of(steps: list[dict[str, Any]], name: str) -> int:
    return next(i for i, step in enumerate(steps) if step.get("name") == name)


# --- the lock is checked, and checked first -----------------------------------


def test_ci_runs_an_explicit_lock_check() -> None:
    run = str(_named(_ci_steps(), "lock-check").get("run", ""))
    assert "tools.lockfile" in run and "verify" in run, (
        f"lock-check must invoke the offline lock verifier; got {run!r}"
    )
    assert LOCK_ID in run, f"lock-check must verify {LOCK_ID}; got {run!r}"


def test_lock_check_precedes_the_install() -> None:
    """Fail fast, and fail before spending minutes installing a graph we distrust."""
    steps = _ci_steps()
    assert _index_of(steps, "lock-check") < _index_of(steps, "frozen-install"), (
        "lock-check must run before frozen-install; checking the lock only after "
        "installing from it wastes the check's cheapest property"
    )


# --- the install is frozen -----------------------------------------------------


def test_ci_installs_from_the_hashed_lock() -> None:
    run = str(_named(_ci_steps(), "frozen-install").get("run", ""))
    assert "--require-hashes" in run, (
        f"frozen-install must pass --require-hashes; got {run!r}. Without it pip "
        "resolves, and CI can install versions the lock never sanctioned."
    )
    assert LOCK_REQUIREMENTS in run, f"frozen-install must install {LOCK_REQUIREMENTS}; got {run!r}"
    assert "--no-deps" in run, (
        "installing the project itself must use --no-deps, or pip re-resolves the "
        f"dependency graph and defeats the freeze; got {run!r}"
    )


def test_ci_runs_pip_check() -> None:
    run = str(_named(_ci_steps(), "pip-check").get("run", ""))
    assert re.search(r"pip\s+check", run), f"pip-check must run `pip check`; got {run!r}"


# --- advisory scanning and SBOM ------------------------------------------------


def test_ci_runs_advisory_scanning_with_derived_ignores() -> None:
    run = str(_named(_ci_steps(), "advisory-scan").get("run", ""))
    assert "pip_audit" in run or "pip-audit" in run, (
        f"advisory-scan must run pip-audit; got {run!r}"
    )
    assert "tools.advisories" in run and "pip-audit-args" in run, (
        "the ignore list must be derived from security/advisory-exceptions.yaml, not "
        f"maintained in the workflow; got {run!r}"
    )
    assert "--ignore-vuln" not in run, (
        "advisory-scan must not hardcode --ignore-vuln. A suppression written here "
        "escapes the exception schema entirely: no expiry, no owner, no rationale, "
        "no invariant, and no test asserting any of them."
    )
    assert "--skip-editable" in run, (
        "advisory-scan must explicitly skip the unpublished editable paper-rag "
        f"distribution while auditing its frozen dependencies; got {run!r}"
    )
    assert "--strict" not in run, (
        "pip-audit --strict turns the intentional --skip-editable result into a "
        "dependency-collection failure before findings are reported"
    )


def test_ci_validates_the_exception_file_before_scanning() -> None:
    run = str(_named(_ci_steps(), "advisory-scan").get("run", ""))
    validate = run.find("tools.advisories validate")
    audit = max(run.find("pip_audit"), run.find("pip-audit "))
    assert validate != -1, f"advisory-scan must validate the exceptions file; got {run!r}"
    assert validate < audit, (
        "the exceptions file must be validated before it is used to suppress "
        "findings; otherwise an invalid file could silence a real advisory"
    )


def test_ci_generates_an_sbom_from_the_installed_environment() -> None:
    steps = _ci_steps()
    run = str(_named(steps, "sbom").get("run", ""))
    assert "cyclonedx-py" in run, f"sbom must run cyclonedx-py; got {run!r}"
    assert "environment" in run, (
        "the SBOM must be generated from the installed environment, not from the "
        f"declarations; got {run!r}. Declarations omit the transitive closure."
    )
    assert _index_of(steps, "frozen-install") < _index_of(steps, "sbom"), (
        "the SBOM must be produced after the frozen install, or it inventories an "
        "environment nobody shipped"
    )


def test_the_sbom_is_uploaded_even_when_the_build_fails() -> None:
    uploads = [
        step
        for step in _ci_steps()
        if "upload-artifact" in str(step.get("uses", "")) and "sbom" in str(step.get("with", {}))
    ]
    assert uploads, "the SBOM must be uploaded as an artifact"
    assert any(str(step.get("if", "")).strip() == "always()" for step in uploads), (
        "the SBOM upload must run with if: always(); a failed build is precisely "
        "when the inventory of what was installed is most worth having"
    )


# --- the negative contract: nothing may quietly un-freeze the install ----------


def test_no_step_performs_an_unfrozen_install() -> None:
    """The one that actually holds the line.

    Every ``pip install`` in the job must either install from the hashed lock or
    install the project alone with ``--no-deps``. A bare ``pip install -e '.[dev]'``
    resolves dependencies at CI time — which is the defect S02A exists to remove,
    and the most natural way for someone to 'fix' a red lock-check.
    """
    offenders: list[str] = []
    for step in _ci_steps():
        run = str(step.get("run", ""))
        for line in run.splitlines():
            stripped = line.strip()
            if not re.search(r"\bpip\s+install\b", stripped):
                continue
            if "--require-hashes" in stripped or "--no-deps" in stripped:
                continue
            # A continuation line belonging to a frozen install is fine.
            if stripped.endswith("\\"):
                continue
            offenders.append(f"{step.get('name') or '<unnamed>'}: {stripped}")

    assert offenders == [], (
        "unfrozen `pip install` found in CI: "
        f"{offenders}. Every install must come from {LOCK_REQUIREMENTS} with "
        "--require-hashes, or be the project itself with --no-deps."
    )


def test_contract_module_carries_no_group_marker() -> None:
    """Must run in the unconditional full-suite step, like the S01 contract."""
    assert "pytestmark" not in globals(), (
        "test_s02a_ci_contract must not declare pytestmark; deleting a marked group "
        "step would otherwise also stop this contract from running"
    )


# --- the lock-generation workflow ----------------------------------------------


def test_lock_workflow_resolves_and_gates_on_the_committed_lock() -> None:
    steps = _steps(LOCK_PATH, "linux-lock")
    scripts = " ".join(str(step.get("run", "")) for step in steps)
    assert "tools.regen_lock" in scripts and "generate" in scripts, (
        "lockfile.yml must actually re-resolve the graph; the offline fingerprint "
        "cannot see a new transitive dependency or a yanked release"
    )
    assert "git ls-files --error-unmatch" in scripts and LOCK_REQUIREMENTS in scripts, (
        "lockfile.yml must first prove the generated lock is tracked; git diff ignores "
        "untracked files and otherwise lets a missing committed lock pass"
    )
    assert "git diff" in scripts and LOCK_REQUIREMENTS in scripts, (
        "lockfile.yml must fail when a tracked committed lock differs from a fresh "
        "resolution; without that comparison the re-resolution proves nothing"
    )
    assert "--require-hashes" in scripts, (
        "lockfile.yml must prove the resolved lock actually installs frozen. pip "
        "rejects a hashed install whose build requirements are unpinned, and no "
        "static check can see that."
    )


def test_lock_workflow_uploads_the_resolution_even_on_failure() -> None:
    """When this job fails, the artifact it produced *is* the fix."""
    uploads = [
        step
        for step in _steps(LOCK_PATH, "linux-lock")
        if "upload-artifact" in str(step.get("uses", ""))
    ]
    assert uploads, "lockfile.yml must upload the resolved lock"
    assert any(str(step.get("if", "")).strip() == "always()" for step in uploads), (
        "the resolved-lock upload must run with if: always(), so a stale-lock failure "
        "hands the author the corrected file instead of only a complaint"
    )


@pytest.mark.parametrize("trigger", ["workflow_dispatch", "pull_request"])
def test_lock_workflow_can_be_run_on_demand_and_on_dependency_changes(trigger: str) -> None:
    document = yaml.safe_load(LOCK_PATH.read_text(encoding="utf-8"))
    # PyYAML parses the bare key `on` as the boolean True.
    triggers = document.get("on") or document.get(True) or {}
    assert trigger in triggers, (
        f"lockfile.yml must be triggerable by {trigger!r}; without pull_request the "
        "gate never runs on the change that alters the graph, and without "
        "workflow_dispatch the lock cannot be regenerated deliberately"
    )
