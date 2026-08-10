"""S02A — dependency drift reproduction and lock invariants (ADR-041).

These tests are written **red on purpose** (roadmap rule #2: reproduce the defect
with deterministic failing reproductions before fixing it). Against the tree as it
stands they fail because no lock exists: `pyproject.toml` declares open lower
bounds and nothing records a resolved graph.

The defect is not hypothetical. During PR #7, CI's ``pip install`` resolved ruff
**0.16.0** while the engineer's venv held **0.15.22**; the two disagreed on
Markdown Python-block formatting, so a locally-clean ``ruff format --check .``
failed a required check. Trace T004 first misdiagnosed it as "CI enables preview
mode"; T007/T008 corrected the root cause to unpinned version drift. The engineer
trace still carries a §3 "version-drift caveat" that is a documentation
workaround for exactly this. S02A removes the cause; these tests are what make
its return a red build rather than a surprise.

Offline and deterministic by construction: nothing here resolves dependencies or
touches the network. CI additionally regenerates the lock with ``pip-compile`` and
diffs it, which catches what a fingerprint cannot (new transitive dependencies,
yanked releases, changed resolution for unchanged declarations). Static contract
plus live check, the same two-part shape S01 established for the CI groups.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from tools.lockfile import (
    LOCK_FILES,
    PINNED_TOOLS,
    PYPROJECT,
    declarations_fingerprint,
    exact_pin,
    lock_fingerprint,
    lock_is_current,
    parse_lock,
    read_declarations,
    requirement_name,
)
from tools.regen_lock import _normalize_local_project_path

pytestmark = pytest.mark.security_regression

LOCK_IDS = sorted(LOCK_FILES)


def test_lock_generation_normalizes_checkout_specific_project_paths() -> None:
    """The same graph must not differ merely because the checkout path changed."""

    body = (
        "pypdf==6.15.0 \\\n"
        "    --hash=sha256:deadbeef\n"
        "    # via paper-rag (/private/tmp/isolation/work/pyproject.toml)\n"
        "typing-extensions==4.0.0\n"
        "    # via\n"
        "    #   paper-rag (/home/runner/work/project/pyproject.toml)\n"
    )

    normalized = _normalize_local_project_path(body)

    assert "/private/tmp/isolation" not in normalized
    assert "/home/runner/work" not in normalized
    assert "# via paper-rag (pyproject.toml)" in normalized
    assert "#   paper-rag (pyproject.toml)" in normalized


# --- the lock must exist, and be a real hashed lock ---------------------------


@pytest.mark.parametrize("lock_id", LOCK_IDS)
def test_lock_file_is_committed(lock_id: str) -> None:
    """Both platform locks are tracked. RED until M3 generates them."""
    lock = LOCK_FILES[lock_id]
    assert lock.is_file(), (
        f"no committed lock at {lock.relative_to(lock.parents[1])}; dependency "
        "resolution is unreviewed and local/CI installs can diverge (see PR #7, "
        "trace T004/T007/T008)"
    )
    repo_root = Path(__file__).resolve().parents[1]
    relative = lock.relative_to(repo_root)
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", relative.as_posix()],
        cwd=repo_root,
        check=False,
        capture_output=True,
        text=True,
    )
    assert tracked.returncode == 0, (
        f"{relative} exists only as an untracked generated file; dependency locks "
        "must be committed. `git diff` does not report untracked files."
    )


@pytest.mark.parametrize("lock_id", LOCK_IDS)
def test_every_locked_requirement_is_exactly_pinned_and_hashed(lock_id: str) -> None:
    """``--generate-hashes`` output: every entry has ``==`` and at least one hash.

    A lock without hashes still permits a substituted artefact at the same
    version, so the hash requirement is the part that makes the graph *frozen*
    rather than merely *specified*.
    """
    lock = LOCK_FILES[lock_id]
    if not lock.is_file():
        pytest.fail(f"{lock.name} missing; see test_lock_file_is_committed")
    entries = parse_lock(lock)
    assert entries, f"{lock.name} parsed to zero pinned requirements"
    unhashed = sorted(name for name, entry in entries.items() if not entry.hashes)
    assert unhashed == [], f"{lock.name} has entries without hashes: {unhashed}"


# --- the drift reproduction ---------------------------------------------------


@pytest.mark.parametrize("lock_id", LOCK_IDS)
def test_lock_matches_current_declarations(lock_id: str) -> None:
    """The committed lock carries the fingerprint of the committed declarations."""
    lock = LOCK_FILES[lock_id]
    if not lock.is_file():
        pytest.fail(f"{lock.name} missing; see test_lock_file_is_committed")
    recorded = lock_fingerprint(lock)
    assert recorded is not None, (
        f"{lock.name} has no '# declarations-sha256:' header, so staleness cannot "
        "be detected offline"
    )
    assert recorded == declarations_fingerprint(), (
        f"{lock.name} was generated from different declarations than pyproject.toml "
        "now contains; regenerate it (see ADR-041 for the exact command)"
    )


def test_changed_declaration_invalidates_the_lock(tmp_path: Path) -> None:
    """**The core requirement**: editing a declaration must invalidate the lock.

    Copies the real ``pyproject.toml``, mutates one dependency bound, and asserts
    the fingerprint changes — so a lock generated before the edit no longer
    matches. Without this, "we have a lock" is a claim rather than a guarantee:
    a stale lock is indistinguishable from a current one.

    Operates on a temp copy; the repository's own files are never modified.
    """
    original = declarations_fingerprint()

    mutated_root = tmp_path / "pyproject.toml"
    shutil.copyfile(PYPROJECT, mutated_root)
    text = mutated_root.read_text(encoding="utf-8")

    decl = read_declarations()
    assert decl.runtime, "pyproject declares no runtime dependencies to mutate"
    target = decl.runtime[0]
    mutated_spec = f"{target}.dev0-sentinel"
    assert target in text, f"could not locate declaration {target!r} to mutate"
    mutated_root.write_text(text.replace(target, mutated_spec, 1), encoding="utf-8")

    mutated = declarations_fingerprint(mutated_root)
    assert mutated != original, (
        "changing a dependency declaration did not change the fingerprint, so a "
        "stale lock would still be accepted — the drift guard is inert"
    )


def test_lock_is_current_helper_rejects_a_missing_fingerprint(tmp_path: Path) -> None:
    """A lock with no fingerprint header is treated as stale, not as current.

    Fail-closed: an unfingerprinted lock is unverifiable, and unverifiable must
    not read as valid.
    """
    bare = tmp_path / "bare.txt"
    bare.write_text("anyio==4.0.0 --hash=sha256:deadbeef\n", encoding="utf-8")
    assert lock_is_current(bare) is False


# --- declarations and locks agree on membership -------------------------------


@pytest.mark.parametrize("lock_id", LOCK_IDS)
def test_every_declared_dependency_appears_in_the_lock(lock_id: str) -> None:
    """Merge gate: unlocked declarations are zero."""
    lock = LOCK_FILES[lock_id]
    if not lock.is_file():
        pytest.fail(f"{lock.name} missing; see test_lock_file_is_committed")
    locked = set(parse_lock(lock))
    missing = sorted(name for name in read_declarations().names() if name not in locked)
    assert missing == [], f"declared but absent from {lock.name}: {missing}"


# --- tool pinning: the PR #7 failure class ------------------------------------


@pytest.mark.parametrize("tool", PINNED_TOOLS)
def test_dev_tooling_is_pinned_exactly(tool: str) -> None:
    """Ruff/mypy/pytest must be declared with ``==``, not an open lower bound.

    An open bound is what let CI and local resolve different ruff versions and
    disagree about formatting while both were "clean".
    """
    specs = [
        spec
        for spec in read_declarations().all_specs()
        if requirement_name(spec) == requirement_name(tool)
    ]
    assert specs, f"{tool} is not declared in pyproject.toml"
    unpinned = [spec for spec in specs if exact_pin(spec) is None]
    assert unpinned == [], (
        f"{tool} declared with an open bound {unpinned}; local and CI can resolve "
        "different versions (PR #7: ruff 0.16.0 in CI vs 0.15.22 locally)"
    )


@pytest.mark.parametrize("tool", PINNED_TOOLS)
def test_installed_tool_version_matches_the_declared_pin(tool: str) -> None:
    """The running environment agrees with the declaration.

    This is the assertion that would have turned PR #7's failure into a local red
    test instead of a red required check after push.
    """
    from importlib.metadata import PackageNotFoundError, version

    specs = [
        spec
        for spec in read_declarations().all_specs()
        if requirement_name(spec) == requirement_name(tool)
    ]
    if not specs:
        pytest.fail(f"{tool} is not declared in pyproject.toml")
    pinned = exact_pin(specs[0])
    if pinned is None:
        pytest.fail(f"{tool} is not exactly pinned; see test_dev_tooling_is_pinned_exactly")
    try:
        installed = version(tool)
    except PackageNotFoundError:  # pragma: no cover - tool always installed in dev
        pytest.fail(f"{tool} is declared but not installed in this environment")
    assert installed == pinned, (
        f"{tool} {installed} installed but {pinned} declared; this environment does "
        "not match the reviewed dependency graph"
    )
