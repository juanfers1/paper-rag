"""S02A — the advisory-exception schema must reject unreviewable exceptions.

A suppression mechanism is a security control in its own right. The failure mode
is not "the scanner missed something"; it is "someone silenced a finding in a way
nobody could later audit". These tests fix the four ways that happens:

* **expired** — an exception that outlived its review and kept suppressing.
* **wildcard** — a pattern that absorbs future, never-assessed advisories.
* **ownerless** — nothing for the expiry review to fall to.
* **rationale-free** — a suppression with no recorded reasoning at all.

Each is asserted against ``tools.advisories.validate_entry`` with a fixed
``today``, so the suite cannot start passing or failing because of the calendar.

The live exceptions file is validated too, and every invariant it names must
resolve to a test file that exists — otherwise an exception could cite an
enforcer that was deleted, which is the "justified by a paragraph" failure the
design exists to prevent.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
import yaml
from tools.advisories import (
    EXCEPTIONS_FILE,
    INVARIANT_ENFORCERS,
    MAX_EXPIRY_HORIZON,
    REPO_ROOT,
    REQUIRED_FIELDS,
    load_document,
    load_exceptions,
    pip_audit_ignore_args,
    validate_document,
    validate_entry,
)

pytestmark = pytest.mark.security_regression

# Fixed so these tests are deterministic; nothing here reads the real clock.
TODAY = date(2026, 8, 1)

VALID_ENTRY: dict[str, Any] = {
    "id": "CVE-2026-45829",
    "package": "chromadb",
    "rationale": (
        "The vulnerable server surface is never started; Chroma is used only as an "
        "embedded PersistentClient against a local path."
    ),
    "invariant": "chroma-embedded-only",
    "owner": "juanfers1",
    "expires": date(2026, 12, 1),
}


def _entry(**overrides: Any) -> dict[str, Any]:
    entry = dict(VALID_ENTRY)
    entry.update(overrides)
    return entry


def _problems(**overrides: Any) -> list[str]:
    return validate_entry(_entry(**overrides), today=TODAY)


# --- the control itself must work on a good entry ------------------------------


def test_a_complete_exception_validates() -> None:
    """Baseline: without this, every rejection test below could pass vacuously."""
    assert _problems() == []


# --- the four required rejections ---------------------------------------------


def test_expired_exception_is_rejected() -> None:
    """An exception past its expiry must stop being an exception."""
    problems = _problems(expires=TODAY - timedelta(days=1))
    assert problems, "an expired exception was accepted"
    assert any("expired" in problem for problem in problems), problems


def test_exception_expiring_today_is_rejected() -> None:
    """Boundary: expiry is exclusive, so 'expires today' is already lapsed.

    Off-by-one here would grant a silent extra day of suppression, and the day an
    exception lapses is precisely the day it must become visible.
    """
    problems = _problems(expires=TODAY)
    assert any("expired" in problem for problem in problems), problems


def test_wildcard_advisory_id_is_rejected() -> None:
    """A pattern would absorb advisories nobody assessed."""
    for wildcard in ("CVE-2026-*", "GHSA-*", "*", "CVE-2026-458??"):
        problems = validate_entry(_entry(id=wildcard), today=TODAY)
        assert any("wildcard" in problem for problem in problems), (wildcard, problems)


def test_ownerless_exception_is_rejected() -> None:
    """Missing, blank, and placeholder owners are all ownerless."""
    for owner in (None, "", "   ", "TBD", "team", "unknown"):
        problems = validate_entry(_entry(owner=owner), today=TODAY)
        assert problems, f"owner {owner!r} was accepted"
        assert any("owner" in problem for problem in problems), (owner, problems)


def test_rationale_free_exception_is_rejected() -> None:
    """Missing, blank, placeholder, and too-thin rationales are all rejected."""
    for rationale in (None, "", "   ", "known", "TBD", "accepted", "not exploitable"):
        problems = validate_entry(_entry(rationale=rationale), today=TODAY)
        assert problems, f"rationale {rationale!r} was accepted"
        assert any("rationale" in problem for problem in problems), (rationale, problems)


# --- the remaining schema guarantees ------------------------------------------


@pytest.mark.parametrize("field", REQUIRED_FIELDS)
def test_every_required_field_is_actually_required(field: str) -> None:
    """Parametrised over the declared list, so adding a field cannot skip its test."""
    entry = _entry()
    del entry[field]
    problems = validate_entry(entry, today=TODAY)
    assert any(repr(field) in problem for problem in problems), (field, problems)


def test_unknown_invariant_is_rejected() -> None:
    """An exception may only lean on an invariant something enforces."""
    problems = _problems(invariant="chroma-is-probably-fine")
    assert any("invariant" in problem for problem in problems), problems


def test_indefinite_expiry_is_rejected() -> None:
    """A far-future expiry is a permanent exception wearing a date."""
    problems = _problems(expires=TODAY + MAX_EXPIRY_HORIZON + timedelta(days=1))
    assert any("permanent" in problem for problem in problems), problems


def test_malformed_advisory_id_is_rejected() -> None:
    for bad in ("CVE-45829", "chromadb-bug", "CVE-2026-45829-and-friends", "GHSA-abc"):
        problems = validate_entry(_entry(id=bad), today=TODAY)
        assert problems, f"advisory id {bad!r} was accepted"


def test_duplicate_advisory_entries_are_rejected() -> None:
    """Two entries for one advisory means one of them was never reviewed."""
    document = {"version": 1, "exceptions": [_entry(), _entry()]}
    problems = validate_document(document, today=TODAY)
    assert any("duplicated" in problem for problem in problems), problems


# --- the live file -------------------------------------------------------------


def test_committed_exceptions_file_is_valid_today() -> None:
    """The real file, against the real clock. This is the merge gate."""
    problems = validate_document(load_document(), today=date.today())
    assert problems == [], f"security/advisory-exceptions.yaml is invalid: {problems}"


def test_committed_exceptions_file_parses_as_the_documented_schema() -> None:
    raw = yaml.safe_load(EXCEPTIONS_FILE.read_text(encoding="utf-8"))
    assert isinstance(raw, dict) and raw.get("version") == 1
    assert isinstance(raw.get("exceptions"), list)


def test_every_named_invariant_has_a_test_file_that_exists() -> None:
    """The registry must point at real enforcers, not at deleted ones.

    Without this, an exception could name an invariant whose test was removed and
    still validate — the paper-justification failure, one indirection further out.
    """
    missing = {
        name: relative
        for name, relative in INVARIANT_ENFORCERS.items()
        if not (REPO_ROOT / relative).is_file()
    }
    assert missing == {}, f"invariants cite enforcers that do not exist: {missing}"


def test_chroma_exception_is_present_and_bound_to_the_embedded_invariant() -> None:
    """CVE-2026-45829 is accepted *conditionally*, per the S02A directive.

    Asserting the binding here means the conditionality survives an edit to the
    YAML: dropping the invariant, or repointing it elsewhere, fails this test.
    """
    entries = {entry.advisory_id: entry for entry in load_exceptions()}
    entry = entries.get("CVE-2026-45829")
    assert entry is not None, "CVE-2026-45829 is not recorded in the exceptions file"
    assert entry.package == "chromadb"
    assert entry.invariant == "chroma-embedded-only", (
        "the CVE-2026-45829 exception must remain bound to the embedded-only "
        "invariant; without that binding it is an unconditional suppression"
    )
    assert entry.is_active(date.today()), (
        "the CVE-2026-45829 exception has lapsed; renew it with fresh reasoning or "
        "remove it, but do not let it keep suppressing the finding"
    )


def test_pip_audit_args_are_derived_from_active_entries_only() -> None:
    """CI's ignore list comes from this file, and expiry actually takes effect."""
    args = pip_audit_ignore_args(today=date.today())
    assert args[0::2] == ["--ignore-vuln"] * (len(args) // 2)
    assert "CVE-2026-45829" in args[1::2]

    # Far future: everything has lapsed, so nothing may be suppressed.
    lapsed = pip_audit_ignore_args(today=date.today() + timedelta(days=4000))
    assert lapsed == [], (
        "expired exceptions still produced --ignore-vuln flags; the expiry would be "
        "decorative and findings would stay hidden after review lapsed"
    )
