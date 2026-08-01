"""Dependency-lock inspection helpers (S02A, ADR-041).

Pure, offline, deterministic. Nothing here resolves dependencies or touches the
network — that is ``pip-compile``'s job, and it runs in CI and at lock-regeneration
time. These helpers answer the cheaper question CI and pytest both need:

    *does the committed lock still correspond to the committed declarations?*

The mechanism is a **declaration fingerprint**: a sha256 over the canonicalised
dependency declarations from ``pyproject.toml``, written into each lock as a
``# declarations-sha256:`` header when the lock is generated. Changing a
declaration changes the fingerprint, so a stale lock is detectable without a
resolver, a network, or a matching interpreter.

This is deliberately the static half of a two-part guard, mirroring the CI
contract pattern S01 established: the fingerprint catches "declarations changed,
lock not regenerated" in milliseconds and offline, while CI additionally
regenerates the lock with ``pip-compile`` and diffs it, which catches the cases a
fingerprint cannot see (a new transitive dependency, a yanked release, a changed
resolution for unchanged declarations). Neither half is sufficient alone.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = REPO_ROOT / "pyproject.toml"
REQUIREMENTS_DIR = REPO_ROOT / "requirements"

# Locks committed for this project. Both are generated from the same
# declarations; see ADR-041 "Platform scope".
LOCK_FILES = {
    "linux-py312": REQUIREMENTS_DIR / "linux-py312.txt",
    "macos-py312": REQUIREMENTS_DIR / "macos-py312.txt",
}

FINGERPRINT_HEADER = "# declarations-sha256:"

# Dev tooling whose version must be identical locally and in CI. Drift here is
# what broke PR #7 (ruff 0.16.0 in CI vs 0.15.22 locally); see trace T004/T007/T008.
PINNED_TOOLS = ("ruff", "mypy", "pytest")

_REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_EXACT_PIN = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*==\s*([^\s;#]+)")


def _normalize(name: str) -> str:
    """PEP 503 normalisation, so ``types-PyYAML`` and ``types_pyyaml`` compare equal."""
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True)
class Declarations:
    """Dependency declarations as written in ``pyproject.toml``."""

    runtime: tuple[str, ...]
    optional: tuple[tuple[str, tuple[str, ...]], ...]
    requires_python: str

    def names(self) -> set[str]:
        out = {requirement_name(spec) for spec in self.runtime}
        for _extra, specs in self.optional:
            out |= {requirement_name(spec) for spec in specs}
        return {name for name in out if name}

    def all_specs(self) -> tuple[str, ...]:
        specs = list(self.runtime)
        for _extra, extra_specs in self.optional:
            specs.extend(extra_specs)
        return tuple(specs)


def requirement_name(spec: str) -> str:
    """Normalised distribution name from a requirement string."""
    match = _REQUIREMENT_NAME.match(spec)
    return _normalize(match.group(1)) if match else ""


def exact_pin(spec: str) -> str | None:
    """Return the pinned version if ``spec`` uses ``==``, else ``None``."""
    match = _EXACT_PIN.match(spec)
    return match.group(2) if match else None


def read_declarations(pyproject: Path = PYPROJECT) -> Declarations:
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    project = data.get("project", {})
    optional = project.get("optional-dependencies", {}) or {}
    return Declarations(
        runtime=tuple(project.get("dependencies", []) or []),
        optional=tuple((extra, tuple(specs or [])) for extra, specs in sorted(optional.items())),
        requires_python=str(project.get("requires-python", "")),
    )


def declarations_fingerprint(pyproject: Path = PYPROJECT) -> str:
    """Stable sha256 over the declarations a lock is generated from.

    Canonicalised (sorted, whitespace-stripped) so that reordering or reindenting
    ``pyproject.toml`` does not spuriously invalidate a lock, while any change to
    *what* is declared does.
    """
    decl = read_declarations(pyproject)
    payload = {
        "requires_python": decl.requires_python.strip(),
        "runtime": sorted(spec.strip() for spec in decl.runtime),
        "optional": {
            extra: sorted(spec.strip() for spec in specs) for extra, specs in decl.optional
        },
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def lock_fingerprint(lock: Path) -> str | None:
    """Read the ``# declarations-sha256:`` header from a lock, if present."""
    if not lock.is_file():
        return None
    for line in lock.read_text(encoding="utf-8").splitlines():
        if line.startswith(FINGERPRINT_HEADER):
            return line[len(FINGERPRINT_HEADER) :].strip()
    return None


@dataclass(frozen=True)
class LockEntry:
    name: str
    version: str
    hashes: tuple[str, ...]


def parse_lock(lock: Path) -> dict[str, LockEntry]:
    """Parse a ``pip-compile --generate-hashes`` requirements file.

    Handles the backslash line continuations pip-compile emits, where a pin and
    its hashes span several physical lines.
    """
    if not lock.is_file():
        return {}
    text = lock.read_text(encoding="utf-8")
    # Join continuations so each logical requirement is one line.
    joined = text.replace("\\\n", " ")
    entries: dict[str, LockEntry] = {}
    for raw in joined.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        version = exact_pin(line)
        name = requirement_name(line)
        if not name or version is None:
            continue
        hashes = tuple(part.split("=", 1)[1] for part in line.split() if part.startswith("--hash="))
        entries[name] = LockEntry(name=name, version=version, hashes=hashes)
    return entries


def lock_is_current(lock: Path, pyproject: Path = PYPROJECT) -> bool:
    """True when ``lock`` carries the fingerprint of the current declarations."""
    recorded = lock_fingerprint(lock)
    return recorded is not None and recorded == declarations_fingerprint(pyproject)


def verify(platform_id: str) -> list[str]:
    """Offline invariants for one committed lock. Empty list means valid.

    Deliberately cheap and dependency-free: this is the check CI can afford to run
    on *every* push, before anything is installed, so a stale lock fails in seconds
    rather than after a multi-minute resolution.
    """
    lock = LOCK_FILES.get(platform_id)
    if lock is None:
        return [f"unknown platform id {platform_id!r}; expected one of {sorted(LOCK_FILES)}"]
    if not lock.is_file():
        return [f"{lock} does not exist; nothing pins this platform's dependency graph"]

    problems: list[str] = []
    recorded, expected = lock_fingerprint(lock), declarations_fingerprint()
    if recorded is None:
        problems.append(
            f"{lock.name} has no {FINGERPRINT_HEADER!r} header, so staleness is undetectable"
        )
    elif recorded != expected:
        problems.append(
            f"{lock.name} was generated from different declarations than pyproject.toml "
            f"now contains ({recorded} != {expected}); regenerate it"
        )

    entries = parse_lock(lock)
    if not entries:
        problems.append(f"{lock.name} parsed to zero pinned requirements")
    unhashed = sorted(name for name, entry in entries.items() if not entry.hashes)
    if unhashed:
        problems.append(f"{lock.name} has entries without hashes: {unhashed}")
    missing = sorted(name for name in read_declarations().names() if name not in entries)
    if missing:
        problems.append(f"declared but absent from {lock.name}: {missing}")

    return problems


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - thin CLI
    import argparse

    parser = argparse.ArgumentParser(description="Verify a committed dependency lock (offline).")
    parser.add_argument("action", choices=("verify",))
    parser.add_argument("--platform-id", required=True, help=f"one of {sorted(LOCK_FILES)}")
    args = parser.parse_args(argv)

    problems = verify(args.platform_id)
    if problems:
        print(f"lock verification FAILED for {args.platform_id}:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    entries = parse_lock(LOCK_FILES[args.platform_id])
    print(f"lock OK: {args.platform_id}, {len(entries)} pinned requirements, all hashed")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
