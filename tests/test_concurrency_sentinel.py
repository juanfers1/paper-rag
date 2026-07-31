"""Concurrency CI-group sentinel (S01 wires the group; S07 populates it).

Roadmap rule #11: concurrency regressions must run in required CI. S01 adds the
named CI step and this sentinel so the group is never empty (an empty group
exits code 5 and fails CI). S07 adds real concurrency/isolation tests alongside
this sentinel; it is the group's permanent wiring guard, not a placeholder.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.concurrency


def test_concurrency_group_is_wired(request: pytest.FixtureRequest) -> None:
    """The concurrency marker is registered and this sentinel runs under it.

    This is intentionally a wiring check, not a behavioral test: S01 establishes
    the group in CI; S07 adds SQLite/connection-isolation stress tests. Keeping
    the sentinel means the CI step always has at least one test to run.
    """
    raw = request.config.getini("markers") or []
    registered = {str(entry).split(":", 1)[0].strip() for entry in raw}
    assert "concurrency" in registered, (
        "concurrency marker is not registered; the required CI group is misconfigured"
    )
    # This test itself carries the concurrency marker; assert it was selected.
    assert any(m.name == "concurrency" for m in request.node.iter_markers()), (
        "sentinel is not marked concurrency; the group wiring is broken"
    )
