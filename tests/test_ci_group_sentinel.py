"""Sentinel: prove the required CI groups (security-regressions, concurrency) exist.

Roadmap rule #11: security/concurrency regressions must run in required CI, not
an optional job. This sentinel fails if either required marker is unregistered
or carries no tests — which would mean CI's named group step runs zero tests
and silently stops guarding the boundary. It is itself marked security_regression
so it runs in the same group it guards.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.security_regression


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
