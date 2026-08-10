"""Static CI workflow contract for the S01 required groups (Sol amendment 5).

Sol's rejection of the first design: *"Do not claim a test can dynamically detect
an execution step that has been deleted without an independent workflow contract."*
A sentinel that only reads ``PAPERRAG_CI_GROUP`` at runtime cannot fail when the
step that exports it has been removed — the sentinel simply never runs in that
mode.

This module is the independent contract. It parses ``.github/workflows/ci.yml`` as
data and asserts the required named steps exist with their exact marker selections
and distinct environment values. It carries **no** group marker of its own, so it
runs in the unconditional full-suite step; deleting either named step below still
turns CI red here.

The runtime half lives in ``test_ci_group_sentinel.py`` and
``test_concurrency_sentinel.py``: when selected under a named step, each asserts
that step's exact ``PAPERRAG_CI_GROUP`` value. Together the two halves cover both
"the step is described" and "the step actually ran this group".
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOW_PATH = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"

# (step name, required pytest marker selection, required PAPERRAG_CI_GROUP value)
REQUIRED_GROUP_STEPS: tuple[tuple[str, str, str], ...] = (
    ("security-regressions", "security_regression", "security-regression"),
    ("concurrency", "concurrency", "concurrency"),
)


def _load_workflow() -> dict[str, Any]:
    assert WORKFLOW_PATH.is_file(), f"CI workflow missing at {WORKFLOW_PATH}"
    loaded = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), "ci.yml did not parse as a mapping"
    return loaded


def _test_job_steps() -> list[dict[str, Any]]:
    workflow = _load_workflow()
    jobs = workflow.get("jobs") or {}
    assert "test" in jobs, "ci.yml must define a 'test' job carrying the required groups"
    steps = jobs["test"].get("steps") or []
    assert isinstance(steps, list) and steps, "the 'test' job must define steps"
    return [s for s in steps if isinstance(s, dict)]


def _step_by_name(name: str) -> dict[str, Any]:
    matches = [s for s in _test_job_steps() if s.get("name") == name]
    assert len(matches) == 1, (
        f"expected exactly one CI step named {name!r}; found {len(matches)}. "
        "The S01 required CI group step must exist and must not be duplicated."
    )
    return matches[0]


@pytest.mark.parametrize(("step_name", "marker", "group_value"), REQUIRED_GROUP_STEPS)
def test_required_group_step_exists_and_selects_its_marker(
    step_name: str, marker: str, group_value: str
) -> None:
    """Each required group runs as its own named step with the exact marker selection."""
    step = _step_by_name(step_name)
    run = str(step.get("run", ""))
    assert "pytest" in run, f"CI step {step_name!r} must invoke pytest; got {run!r}"
    assert f'-m "{marker}"' in run or f"-m '{marker}'" in run, (
        f"CI step {step_name!r} must select the {marker!r} marker explicitly; got {run!r}. "
        "Widening or removing the selection would let a boundary regression skip the group."
    )


@pytest.mark.parametrize(("step_name", "marker", "group_value"), REQUIRED_GROUP_STEPS)
def test_required_group_step_exports_its_expected_environment_value(
    step_name: str, marker: str, group_value: str
) -> None:
    """The step must export the exact PAPERRAG_CI_GROUP value its sentinel checks."""
    step = _step_by_name(step_name)
    env = step.get("env") or {}
    assert isinstance(env, dict), f"CI step {step_name!r} must define an env mapping"
    actual = env.get("PAPERRAG_CI_GROUP")
    assert actual == group_value, (
        f"CI step {step_name!r} must export PAPERRAG_CI_GROUP={group_value!r} "
        f"(got {actual!r}). The runtime sentinel asserts this exact value, so a "
        "mismatch means the sentinel is no longer proving this step ran."
    )


def test_required_group_environment_values_are_distinct() -> None:
    """Distinct values stop one step's sentinel from being satisfied by another step."""
    values = [group_value for _, _, group_value in REQUIRED_GROUP_STEPS]
    assert len(values) == len(set(values)), (
        "PAPERRAG_CI_GROUP values must be distinct per group; identical values would let "
        "the security sentinel pass while only the concurrency step ran."
    )


def test_full_suite_step_runs_without_a_group_value() -> None:
    """The unconditional full-suite step must not set PAPERRAG_CI_GROUP.

    This is what makes the runtime sentinels' "skip when unset" branch correct, and
    it is why this static contract must carry no group marker: it has to execute in
    the step that has no group value.
    """
    steps = _test_job_steps()
    bare_pytest = [
        s
        for s in steps
        if s.get("name") is None and str(s.get("run", "")).strip() == "python -m pytest"
    ]
    assert bare_pytest, "ci.yml must keep an unconditional full-suite 'python -m pytest' step"
    for step in bare_pytest:
        env = step.get("env") or {}
        assert "PAPERRAG_CI_GROUP" not in env, (
            "the full-suite step must not set PAPERRAG_CI_GROUP; the sentinels rely on "
            "its absence to distinguish 'full suite' from 'named group step'"
        )


def test_contract_module_carries_no_group_marker() -> None:
    """Guard the guard: this module must run in the unconditional full-suite step.

    If someone marks this file ``security_regression``, deleting the
    security-regressions step would also stop this contract from running in the
    step that survives — reintroducing exactly the blind spot Sol identified.
    """
    assert "pytestmark" not in globals(), (
        "test_ci_workflow_contract must not declare pytestmark; it has to run in the "
        "unconditional full-suite step"
    )


def test_sandbox_e2e_is_a_distinct_required_linux_job() -> None:
    workflow = _load_workflow()
    jobs = workflow.get("jobs") or {}
    assert "sandbox-e2e" in jobs, "S06 requires a distinct non-optional sandbox-e2e job"
    job = jobs["sandbox-e2e"]
    assert job.get("runs-on") == "ubuntu-latest"
    steps = [step for step in job.get("steps", []) if isinstance(step, dict)]
    named = {str(step.get("name")): step for step in steps if step.get("name")}
    assert "sandbox-fixture-image" in named
    build = str(named["sandbox-fixture-image"].get("run", ""))
    assert "tests/oci-fixture/Dockerfile" in build and "docker build --pull" in build
    dockerfile = WORKFLOW_PATH.parents[2] / "tests" / "oci-fixture" / "Dockerfile"
    dockerfile_text = dockerfile.read_text(encoding="utf-8")
    assert re.search(r"^FROM\s+\S+@sha256:[0-9a-f]{64}$", dockerfile_text, re.MULTILINE)

    step = named.get("sandbox-e2e")
    assert step is not None
    assert '-m "sandbox_e2e"' in str(step.get("run", ""))
    assert (step.get("env") or {}).get("PAPERRAG_CI_GROUP") == "sandbox-e2e"
