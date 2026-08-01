"""Machine-readable advisory exceptions (S02A, ADR-041).

A dependency scanner that cannot be silenced gets turned off; a scanner that can
be silenced with a free-text comment gets silenced and forgotten. This module is
the middle path: exceptions are *data*, every field that makes an exception
reviewable is mandatory, and the file is validated by the same test suite that
gates merges.

An exception is only accepted when it carries all five:

``id``          the exact advisory, e.g. ``CVE-2026-45829``. No wildcards, no
                ranges, no "all chromadb findings" — an exception must name the
                risk that was actually assessed, not a category that will quietly
                absorb future ones.
``rationale``   why the risk is accepted *here*. Substantive prose, not "known".
``invariant``   the named, code-enforced property the rationale depends on. It
                must map to a test that exists (``INVARIANT_ENFORCERS``), so the
                justification decays into a red build rather than into a lie.
``owner``       an accountable human. "team" and "TBD" are not people.
``expires``     a future date, bounded. Exceptions are loans, not forgiveness.

Offline and deterministic: this module parses and validates, and never talks to a
scanner or the network. ``pip-audit`` consumes the result via
``pip_audit_ignore_args()``, so CI's ignore list is *derived from* the reviewed
file rather than maintained beside it — the two cannot drift apart.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
EXCEPTIONS_FILE = REPO_ROOT / "security" / "advisory-exceptions.yaml"

SCHEMA_VERSION = 1
REQUIRED_FIELDS = ("id", "package", "rationale", "invariant", "owner", "expires")

# Named invariants an exception may lean on, mapped to the test that enforces each.
# Adding a name here without an enforcing test would reintroduce exactly the
# problem this design exists to prevent, which is why the mapping is asserted
# against the filesystem in tests/test_advisory_exceptions.py.
INVARIANT_ENFORCERS: dict[str, str] = {
    "chroma-embedded-only": "tests/test_chroma_embedded_only.py",
}

# Advisory identifier formats accepted by pip-audit's sources (PyPI advisory DB,
# OSV). Anchored: a pattern that merely *contains* a valid id would let
# "CVE-2026-45829-or-anything" through.
_ADVISORY_ID = re.compile(
    r"^(?:CVE-\d{4}-\d{4,}|GHSA-[2-9a-hjkmnp-z]{4}-[2-9a-hjkmnp-z]{4}-[2-9a-hjkmnp-z]{4}|PYSEC-\d{4}-\d+)$"
)
_WILDCARD_CHARS = frozenset("*?[]%")

# A rationale shorter than this cannot state what was assessed and why it is
# acceptable; it is a placeholder wearing a rationale's clothes.
MIN_RATIONALE_CHARS = 40

# Exceptions must be re-reviewed rather than inherited. An expiry further out than
# this is indistinguishable in practice from "never".
MAX_EXPIRY_HORIZON = timedelta(days=365)

_PLACEHOLDER_OWNERS = frozenset({"tbd", "todo", "team", "unknown", "n/a", "na", "-", "someone"})
_PLACEHOLDER_RATIONALES = frozenset(
    {"tbd", "todo", "known", "known issue", "accepted", "n/a", "na"}
)


@dataclass(frozen=True)
class AdvisoryException:
    advisory_id: str
    package: str
    rationale: str
    invariant: str
    owner: str
    expires: date

    def is_active(self, today: date) -> bool:
        return self.expires > today


def _coerce_date(value: Any) -> date | None:
    """YAML gives a ``date`` for an unquoted ISO date and ``str`` for a quoted one."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def validate_entry(entry: Any, *, today: date, index: int = 0) -> list[str]:
    """Return every problem with one exception entry. Empty list means valid.

    Collects all problems rather than raising on the first, so a reviewer sees the
    whole picture in one run instead of peeling them off one at a time.
    """
    where = f"exceptions[{index}]"
    if not isinstance(entry, dict):
        return [f"{where}: expected a mapping, got {type(entry).__name__}"]

    problems: list[str] = []
    label = entry.get("id") if isinstance(entry.get("id"), str) else where

    for field in REQUIRED_FIELDS:
        value = entry.get(field)
        if value is None or (isinstance(value, str) and not value.strip()):
            problems.append(
                f"{label}: missing required field {field!r}; an exception without it "
                "cannot be reviewed or expired"
            )

    advisory_id = entry.get("id")
    if isinstance(advisory_id, str) and advisory_id.strip():
        raw = advisory_id.strip()
        if _WILDCARD_CHARS & set(raw):
            problems.append(
                f"{label}: advisory id {raw!r} contains a wildcard. An exception must "
                "name the single advisory that was assessed; a pattern would silently "
                "absorb future, unreviewed findings"
            )
        elif not _ADVISORY_ID.match(raw):
            problems.append(
                f"{label}: advisory id {raw!r} is not an exact CVE/GHSA/PYSEC identifier"
            )

    rationale = entry.get("rationale")
    if isinstance(rationale, str) and rationale.strip():
        text = " ".join(rationale.split())
        if text.lower().rstrip(".") in _PLACEHOLDER_RATIONALES:
            problems.append(f"{label}: rationale {text!r} is a placeholder, not a rationale")
        elif len(text) < MIN_RATIONALE_CHARS:
            problems.append(
                f"{label}: rationale is {len(text)} characters; at least "
                f"{MIN_RATIONALE_CHARS} are needed to state what was assessed and why "
                "the residual risk is acceptable"
            )

    owner = entry.get("owner")
    if isinstance(owner, str) and owner.strip():
        if owner.strip().lower() in _PLACEHOLDER_OWNERS:
            problems.append(
                f"{label}: owner {owner.strip()!r} is not an accountable person; "
                "expiry review needs someone to fall to"
            )

    invariant = entry.get("invariant")
    if isinstance(invariant, str) and invariant.strip():
        name = invariant.strip()
        if name not in INVARIANT_ENFORCERS:
            problems.append(
                f"{label}: invariant {name!r} is not a known enforced invariant "
                f"(known: {sorted(INVARIANT_ENFORCERS)}). An invariant with no test "
                "behind it is an assertion, and the exception rests on it"
            )

    if "expires" in entry and entry.get("expires") is not None:
        expires = _coerce_date(entry.get("expires"))
        if expires is None:
            problems.append(f"{label}: expires {entry.get('expires')!r} is not an ISO date")
        elif expires <= today:
            problems.append(
                f"{label}: expired on {expires.isoformat()} (today is {today.isoformat()}). "
                "An expired exception must be renewed with fresh reasoning or removed; it "
                "must not keep suppressing the finding"
            )
        elif expires - today > MAX_EXPIRY_HORIZON:
            problems.append(
                f"{label}: expires {expires.isoformat()}, more than "
                f"{MAX_EXPIRY_HORIZON.days} days out; that is a permanent exception "
                "wearing an expiry date"
            )

    return problems


def validate_document(document: Any, *, today: date) -> list[str]:
    """Validate the whole exceptions document. Empty list means valid."""
    if document is None:
        return ["exceptions file is empty; expected a mapping with 'version' and 'exceptions'"]
    if not isinstance(document, dict):
        return [f"exceptions file must be a mapping, got {type(document).__name__}"]

    problems: list[str] = []
    version = document.get("version")
    if version != SCHEMA_VERSION:
        problems.append(f"unsupported schema version {version!r}; expected {SCHEMA_VERSION}")

    entries = document.get("exceptions")
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        return [*problems, f"'exceptions' must be a list, got {type(entries).__name__}"]

    seen: dict[str, int] = {}
    for index, entry in enumerate(entries):
        problems.extend(validate_entry(entry, today=today, index=index))
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            key = entry["id"].strip().upper()
            if key in seen:
                problems.append(
                    f"{key}: duplicated at exceptions[{index}] and exceptions[{seen[key]}]; "
                    "two entries for one advisory means one of them is unreviewed"
                )
            else:
                seen[key] = index

    return problems


def load_document(path: Path = EXCEPTIONS_FILE) -> Any:
    if not path.is_file():
        return None
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_exceptions(path: Path = EXCEPTIONS_FILE) -> list[AdvisoryException]:
    """Parse valid entries. Callers should validate first; this does not re-check."""
    document = load_document(path)
    if not isinstance(document, dict):
        return []
    out: list[AdvisoryException] = []
    for entry in document.get("exceptions") or []:
        if not isinstance(entry, dict):
            continue
        expires = _coerce_date(entry.get("expires"))
        if expires is None:
            continue
        out.append(
            AdvisoryException(
                advisory_id=str(entry.get("id", "")).strip(),
                package=str(entry.get("package", "")).strip(),
                rationale=" ".join(str(entry.get("rationale", "")).split()),
                invariant=str(entry.get("invariant", "")).strip(),
                owner=str(entry.get("owner", "")).strip(),
                expires=expires,
            )
        )
    return out


def pip_audit_ignore_args(path: Path = EXCEPTIONS_FILE, *, today: date | None = None) -> list[str]:
    """``--ignore-vuln`` flags for the *currently active* exceptions only.

    Expired entries are deliberately not emitted. The scanner then reports the
    finding again on the day the exception lapses, which is the entire point of
    having an expiry: lapsing must be visible, not silent.
    """
    today = today or date.today()
    return [
        arg
        for exception in load_exceptions(path)
        if exception.is_active(today)
        for arg in ("--ignore-vuln", exception.advisory_id)
    ]


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - thin CLI
    import argparse
    import shlex

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("validate", "pip-audit-args"))
    args = parser.parse_args(argv)

    if args.action == "validate":
        problems = validate_document(load_document(), today=date.today())
        if problems:
            print("advisory exceptions INVALID:")
            for problem in problems:
                print(f"  - {problem}")
            return 1
        active = [e for e in load_exceptions() if e.is_active(date.today())]
        print(f"advisory exceptions OK: {len(active)} active")
        for exception in active:
            print(f"  - {exception.advisory_id} ({exception.package}) until {exception.expires}")
        return 0

    print(shlex.join(pip_audit_ignore_args()))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
