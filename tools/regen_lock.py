"""Generate and verify the S02A dependency locks (ADR-041).

Two subcommands:

    python -m tools.regen_lock generate [--platform-id linux-py312]
    python -m tools.regen_lock check    [--platform-id linux-py312]

``generate`` runs ``pip-compile`` and writes the lock with a
``# declarations-sha256:`` header. ``check`` regenerates into a temporary file
and compares — the live half of the guard described in ``tools/lockfile.py``.

**Cross-platform honesty.** ``pip-compile`` resolves for the interpreter and
platform it is running on. It cannot faithfully produce a Linux lock from macOS,
because platform-specific wheels (chromadb's Rust bindings, torch via
sentence-transformers) differ. Each lock must therefore be generated *on* its
target platform — a Linux container or CI for ``linux-py312``, the host for
``macos-py312``. ``--platform-id`` exists to name the output file, and the
default is derived from the running platform precisely so that a mismatch is a
deliberate act rather than an accident.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from tools.lockfile import (
    FINGERPRINT_HEADER,
    LOCK_FILES,
    PYPROJECT,
    REQUIREMENTS_DIR,
    declarations_fingerprint,
)

# pip-compile flags, kept in one place so ADR-041, CI and this script cannot drift.
#   --generate-hashes : freeze artefacts, not just versions
#   --strip-extras    : emit plain requirements
#   --no-header       : omit pip-compile's own path-dependent banner so diffs are
#                       stable across machines; we write our own header instead
#   --extra dev       : the lock covers dev tooling, since CI runs ruff/mypy/pytest
#
# Deliberately NOT --quiet. Resolution here is slow: --generate-hashes fetches and
# hashes every candidate artefact, and sentence-transformers pulls torch, which is
# gigabytes of wheels. Silent output makes a working command indistinguishable
# from a hung one, so progress stays visible.
#   --allow-unsafe    : pin pip/setuptools too. pip-tools excludes them by
#                       default, but pip REJECTS a --require-hashes install whose
#                       build requirements are unpinned, so excluding them would
#                       produce a lock that cannot actually be installed frozen.
PIP_COMPILE_FLAGS = (
    "--generate-hashes",
    "--strip-extras",
    "--no-header",
    "--allow-unsafe",
    "--extra",
    "dev",
)

_LOCAL_PROJECT_VIA = re.compile(r"(paper-rag) \([^\n)]*/pyproject\.toml\)")


def default_platform_id() -> str:
    """Platform id for the *running* interpreter."""
    major, minor = sys.version_info[:2]
    if sys.platform.startswith("linux"):
        system = "linux"
    elif sys.platform == "darwin":
        system = "macos"
    else:  # pragma: no cover - unsupported host
        raise SystemExit(f"unsupported platform for locking: {sys.platform}")
    return f"{system}-py{major}{minor}"


def _compile_to(destination: Path) -> None:
    command = [
        sys.executable,
        "-m",
        "piptools",
        "compile",
        *PIP_COMPILE_FLAGS,
        "--output-file",
        str(destination),
        str(PYPROJECT),
    ]
    result = subprocess.run(command, check=False)
    if result.returncode != 0:
        raise SystemExit(f"pip-compile failed with exit code {result.returncode}")


def _normalize_local_project_path(body: str) -> str:
    """Remove checkout-specific paths from pip-compile's ``# via`` comments.

    ``--no-header`` removes pip-tools' banner but not the absolute source path it
    writes for the local editable project. Without this normalization, identical
    resolutions differ between a normal checkout, an isolated worktree, and CI.
    """

    return _LOCAL_PROJECT_VIA.sub(r"\1 (pyproject.toml)", body)


def _with_header(body: str) -> str:
    fingerprint = declarations_fingerprint()
    header = (
        "#\n"
        "# S02A dependency lock (ADR-041). DO NOT EDIT BY HAND.\n"
        "# Regenerate on the matching platform with:\n"
        "#   python -m tools.regen_lock generate\n"
        "#\n"
        f"{FINGERPRINT_HEADER} {fingerprint}\n"
        "#\n"
    )
    return header + _normalize_local_project_path(body)


def generate(platform_id: str) -> int:
    print(
        f"resolving {platform_id} with hashes; this downloads and hashes every "
        "candidate artefact (torch is large) and can take several minutes...",
        flush=True,
    )
    REQUIREMENTS_DIR.mkdir(parents=True, exist_ok=True)
    target = LOCK_FILES.get(platform_id)
    if target is None:
        raise SystemExit(
            f"unknown platform id {platform_id!r}; expected one of {sorted(LOCK_FILES)}"
        )
    with tempfile.TemporaryDirectory() as tmp:
        staged = Path(tmp) / "compiled.txt"
        _compile_to(staged)
        target.write_text(_with_header(staged.read_text(encoding="utf-8")), encoding="utf-8")
    print(f"wrote {target}")
    return 0


def check(platform_id: str) -> int:
    """Regenerate and compare. Non-zero exit means the committed lock is stale."""
    target = LOCK_FILES.get(platform_id)
    if target is None:
        raise SystemExit(
            f"unknown platform id {platform_id!r}; expected one of {sorted(LOCK_FILES)}"
        )
    if not target.is_file():
        print(f"lock check FAILED: {target} does not exist", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        staged = Path(tmp) / "compiled.txt"
        _compile_to(staged)
        expected = _with_header(staged.read_text(encoding="utf-8"))
    actual = target.read_text(encoding="utf-8")
    if expected != actual:
        print(
            f"lock check FAILED: {target.name} does not match a fresh resolution of "
            "pyproject.toml. Regenerate it on this platform with "
            "`python -m tools.regen_lock generate`.",
            file=sys.stderr,
        )
        return 1
    print(f"lock check OK: {target.name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("generate", "check"))
    parser.add_argument(
        "--platform-id",
        default=None,
        help="lock to operate on; defaults to the running platform",
    )
    args = parser.parse_args(argv)
    platform_id = args.platform_id or default_platform_id()
    return generate(platform_id) if args.action == "generate" else check(platform_id)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
