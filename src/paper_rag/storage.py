"""S02B: private local storage — owner-only modes, audit, and tightening.

Application-owned files (SQLite DB and sidecars, chroma tree, raw PDFs, ``.env``)
must be readable by their owner only. This module owns the POSIX mode policy:

- directories are created ``0o700``; sensitive files ``0o600``;
- an audit classifies existing entries as ``refuse`` (foreign owner, or
  group/other-writable) or ``warn`` (group/other-readable);
- tightening is explicit and dry-runnable; external paths (outside the config
  root) are never modified (roadmap S02B: never chmod an external Lean project
  or operator-supplied source PDF).

Audit messages carry paths and modes only — file *contents* are never read here.
On non-POSIX platforms every helper degrades to a no-op beyond plain creation.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600

#: group/other write bits: always refusal-class when set on a sensitive entry.
_UNSAFE_WRITE_BITS = 0o022
#: group/other read bits: warn-class (information disclosure, but not tampering).
_UNSAFE_READ_BITS = 0o044


def _posix() -> bool:
    return os.name == "posix"


def ensure_private_dir(path: Path) -> None:
    """Create ``path`` (and parents) so the final directory is owner-only.

    A pre-existing directory we own is tightened to ``0o700``; a directory owned
    by someone else is left alone (the audit reports it instead).
    """
    path.mkdir(parents=True, exist_ok=True, mode=PRIVATE_DIR_MODE)
    if not _posix():
        return
    st = path.stat()
    if st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) != PRIVATE_DIR_MODE:
        path.chmod(PRIVATE_DIR_MODE)


def create_private_file(path: Path) -> None:
    """Create an empty ``0o600`` file atomically with its mode (umask-proof).

    Existing files are left untouched; ``migrate-permissions`` tightens those.
    """
    if path.exists():
        return
    ensure_private_dir(path.parent)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        fd = os.open(str(path), flags, PRIVATE_FILE_MODE)
    except FileExistsError:  # lost a race; the other creator owns the mode
        return
    os.close(fd)


def write_private_bytes(path: Path, data: bytes) -> None:
    """Write ``data`` to a file that is ``0o600`` from the moment it exists."""
    create_private_file(path)
    path.write_bytes(data)


@dataclass(frozen=True)
class StorageFinding:
    """One audit finding. ``severity`` is ``"refuse"`` or ``"warn"``."""

    path: Path
    mode: int
    severity: str
    reason: str

    def render(self) -> str:
        return f"{self.path} (mode {oct(self.mode)}): {self.reason}"


def audit(paths: list[Path]) -> list[StorageFinding]:
    """Stat-only audit of existing entries; missing paths are skipped.

    Refusal: foreign ownership or group/other-writable. Warning: group/other-
    readable. Contents are never read and never appear in findings.
    """
    if not _posix():
        return []
    findings: list[StorageFinding] = []
    uid = os.getuid()
    for path in paths:
        try:
            st = path.stat()
        except OSError:
            continue
        mode = stat.S_IMODE(st.st_mode)
        if st.st_uid != uid:
            findings.append(StorageFinding(path, mode, "refuse", "not owned by the current user"))
        elif mode & _UNSAFE_WRITE_BITS:
            findings.append(StorageFinding(path, mode, "refuse", "writable by group/other"))
        elif mode & _UNSAFE_READ_BITS:
            findings.append(
                StorageFinding(
                    path,
                    mode,
                    "warn",
                    "readable by group/other; run `paper-rag storage migrate-permissions`",
                )
            )
    return findings


def app_owned_entries(
    root: Path, *, db: Path, chroma: Path, raw_pdfs: Path, env_file: Path
) -> tuple[list[Path], list[Path]]:
    """(directories, files) that S02B owns: existing entries under ``root`` only.

    Anything not under ``root`` is external by definition and excluded, matching
    the card's "do not silently chmod an external path" requirement.
    """

    def owned(path: Path) -> bool:
        return path.exists() and path.is_relative_to(root)

    dirs: list[Path] = []
    files: list[Path] = []
    for sidecar in ("", "-wal", "-shm"):
        candidate = db.parent / (db.name + sidecar)
        if owned(candidate):
            files.append(candidate)
    if owned(db.parent):
        dirs.append(db.parent)
    if owned(env_file):
        files.append(env_file)
    for tree in (chroma, raw_pdfs):
        if not owned(tree):
            continue
        dirs.append(tree)
        for entry in sorted(tree.rglob("*")):
            (dirs if entry.is_dir() else files).append(entry)
    return dirs, files


def tighten(dirs: list[Path], files: list[Path], *, dry_run: bool) -> list[str]:
    """Chmod app-owned entries to the private modes; report each change.

    Returns human-readable ``path: old -> new`` lines (prefixed ``would `` on
    dry runs). Entries already private produce no line.
    """
    if not _posix():
        return []
    report: list[str] = []
    plan = [(d, PRIVATE_DIR_MODE) for d in dirs] + [(f, PRIVATE_FILE_MODE) for f in files]
    for path, target in plan:
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode == target:
            continue
        prefix = "would chmod " if dry_run else "chmod "
        report.append(f"{prefix}{path}: {oct(mode)} -> {oct(target)}")
        if not dry_run:
            path.chmod(target)
    return report
