"""Runtime sentinel for the security-regression CI group (S01, Sol amendment 5).

Roadmap rule #11: security/concurrency regressions must run in required CI, not an
optional job. This module fails if the required marker is unregistered or carries
no tests — which would mean CI's named group step runs zero tests and silently
stops guarding the boundary.

It is only the **runtime half** of a two-part guard:

- ``tests/test_ci_workflow_contract.py`` statically parses
  ``.github/workflows/ci.yml`` and fails if the ``security-regressions`` step, its
  ``-m "security_regression"`` selection, or its
  ``PAPERRAG_CI_GROUP=security-regression`` value is missing. That module carries
  no marker, so it runs in the unconditional full-suite step and therefore still
  fails when the named step is deleted.
- This module asserts, *when actually selected under that named step*, that the
  step's exact environment value is present — proving the step really invoked this
  group rather than the workflow file merely describing it.

Sol rejected the earlier design (a sentinel unconditionally requiring
``PAPERRAG_CI_GROUP``): it fails in the full-suite step where the variable is
intentionally unset, and if it only asserts when selected by ``-m``, deleting the
step means it never runs and cannot detect its own absence. Neither branch here
claims to detect step deletion — the static contract does that.
"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.security_regression

# Must match REQUIRED_GROUP_STEPS in tests/test_ci_workflow_contract.py, which
# asserts the workflow exports exactly this value for this step.
EXPECTED_CI_GROUP = "security-regression"


def _registered_markers(config: pytest.Config) -> set[str]:
    """Marker names registered in pyproject [tool.pytest.ini_options].markers.

    ``getini("markers")`` returns raw "name: description" strings, one per line
    in newer pytest; normalize to the bare name set.
    """
    raw = config.getini("markers") or []
    names: set[str] = set()
    for entry in raw:
        # Entries look like "security_regression: <description>".
        names.add(str(entry).split(":", 1)[0].strip())
    return names


def test_security_regression_group_is_populated(request: pytest.FixtureRequest) -> None:
    """At least one collected test must carry the security_regression marker."""
    registered = _registered_markers(request.config)
    assert "security_regression" in registered, (
        "security_regression marker is not registered; the required CI group is misconfigured"
    )
    # Collected items live on the session, not the config.
    items = list(request.session.items)
    security_items = [
        i for i in items if any(m.name == "security_regression" for m in i.iter_markers())
    ]
    assert len(security_items) >= 2, (
        "security_regression group must contain at least the sentinel + a containment test; "
        f"found {len(security_items)}"
    )


def test_concurrency_group_marker_is_registered(request: pytest.FixtureRequest) -> None:
    """The concurrency marker must be registered even before S07 adds concurrency tests.

    S01 registers the group so CI's named step is wired; S07 populates it. The
    sentinel guards the *registration*, not the population, so it stays green
    once S01 lands and before S07.
    """
    registered = _registered_markers(request.config)
    assert "concurrency" in registered, (
        "concurrency marker is not registered; the required CI group is misconfigured"
    )


def test_named_step_exports_this_groups_environment_value() -> None:
    """When run under a named CI group step, it must be *this* group's step.

    Unset means the unconditional full-suite step, which is legitimate and is
    asserted by the static contract — skip rather than fail. Set to another group's
    value means the security marker was selected by a step claiming to be a
    different group, so the CI wiring no longer matches the contract.
    """
    actual = os.environ.get("PAPERRAG_CI_GROUP")
    if actual is None:
        pytest.skip("not running under a named CI group step (full-suite run)")
    assert actual == EXPECTED_CI_GROUP, (
        f"security_regression tests were selected under PAPERRAG_CI_GROUP={actual!r}, "
        f"expected {EXPECTED_CI_GROUP!r}. The named CI step and the marker selection "
        "have diverged; see tests/test_ci_workflow_contract.py."
    )
