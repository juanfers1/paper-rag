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
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from paper_rag.config.schema import AppConfig

PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600

#: group/other write bits: always refusal-class when set on a sensitive entry.
_UNSAFE_WRITE_BITS = 0o022
#: group/other read bits: warn-class (information disclosure, but not tampering).
_UNSAFE_READ_BITS = 0o044


def _posix() -> bool:
    return os.name == "posix"


def ensure_private_dir(path: Path, *, private_parent: bool = True) -> None:
    """Create ``path`` (and any missing parents) owner-only, ``0o700`` each.

    Every directory *created here* — including intermediate parents — gets
    ``0o700`` explicitly (``mkdir(parents=True)`` would leave parents at the
    umask default). A pre-existing final directory we own is tightened; symlinks
    are never chmodded through; foreign-owned dirs are left for the audit. With
    ``private_parent=False``, a missing final directory is still created private,
    but an existing operator-owned directory and its parents are never chmodded.
    """
    if not private_parent:
        # An absolute, operator-selected tree is external. Create a missing final
        # application data directory privately, but never chmod a pre-existing
        # operator directory or any of its parents.
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.mkdir(mode=PRIVATE_DIR_MODE)
        except FileExistsError:  # lost a creation race; ownership is not ours to assume
            return
        if _posix():
            path.chmod(PRIVATE_DIR_MODE)
        return

    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        try:
            directory.mkdir(mode=PRIVATE_DIR_MODE)
        except FileExistsError:  # lost a creation race; treat as pre-existing
            continue
        if _posix():
            directory.chmod(PRIVATE_DIR_MODE)
    if not _posix() or path.is_symlink():
        return
    st = path.stat()
    if st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) != PRIVATE_DIR_MODE:
        path.chmod(PRIVATE_DIR_MODE)


def create_private_file(path: Path, *, private_parent: bool = True) -> None:
    """Create an empty ``0o600`` file atomically with its mode (umask-proof).

    Existing files are left untouched; ``migrate-permissions`` tightens those.
    ``private_parent=False`` may create a missing operator-selected parent but
    never changes an existing external parent's mode.
    """
    if path.exists():
        return
    if private_parent:
        ensure_private_dir(path.parent)
    else:
        # Explicit operator destinations may be created, but existing external
        # parent directories retain their owner-selected permissions.
        path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        fd = os.open(str(path), flags, PRIVATE_FILE_MODE)
    except FileExistsError:  # lost a race; the other creator owns the mode
        return
    os.close(fd)


def write_private_bytes(path: Path, data: bytes, *, private_parent: bool = True) -> None:
    """Write ``data`` so the final file at ``path`` is a regular ``0o600`` file.

    The bytes land in a same-directory ``0o600`` temp file which then atomically
    replaces ``path``. An existing loose file therefore *ends* private, and an
    existing symlink is replaced as a link — its target is never written
    through or chmodded. ``private_parent=False`` preserves existing external
    parent modes.
    """
    if private_parent:
        ensure_private_dir(path.parent)
    else:
        # Explicit operator destinations may be created, but existing external
        # parent directories retain their owner-selected permissions.
        path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        if _posix():
            os.fchmod(fd, PRIVATE_FILE_MODE)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write_private_text(
    path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    private_parent: bool = True,
) -> None:
    """:func:`write_private_bytes` for text content."""
    write_private_bytes(path, text.encode(encoding), private_parent=private_parent)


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
    root: Path,
    *,
    db: Path | None,
    chroma: Path | None,
    raw_pdfs: Path | None,
    golden: Path | None,
    reports: Path | None,
    env_file: Path,
) -> tuple[list[Path], list[Path]]:
    """(directories, files) that S02B owns: existing entries under ``root`` only.

    Anything not under ``root`` is external by definition and excluded, matching
    the card's "do not silently chmod an external path" requirement.
    """

    root_real = root.resolve()

    def owned(path: Path) -> bool:
        """Real (symlink-free) containment: lexical ``..`` and links to the
        outside both fail; the entry itself may not be a symlink either, so a
        later chmod can never travel through one."""
        if not path.exists() or path.is_symlink():
            return False
        try:
            real = path.resolve(strict=True)
        except OSError:
            return False
        return real.is_relative_to(root_real)

    dirs: list[Path] = []
    files: list[Path] = []
    if db is not None:
        for sidecar in ("", "-wal", "-shm"):
            candidate = db.parent / (db.name + sidecar)
            if owned(candidate):
                files.append(candidate)
        if owned(db.parent):
            dirs.append(db.parent)
    if owned(env_file):
        files.append(env_file)
    for tree in (chroma, raw_pdfs, golden, reports):
        if tree is None:
            continue
        if not owned(tree):
            continue
        dirs.append(tree)
        for parent, child_dirs, child_files in os.walk(tree, followlinks=False):
            base = Path(parent)
            for name in sorted(child_dirs):
                if owned(base / name):
                    dirs.append(base / name)
            for name in sorted(child_files):
                if owned(base / name):
                    files.append(base / name)
    return dirs, files


def configured_app_owned_entries(
    config: AppConfig,
    config_root: Path,
) -> tuple[list[Path], list[Path]]:
    """Return app-owned entries selected by one loaded configuration.

    Relative configured paths are application-owned. Absolute configured paths
    are operator-owned and must never be audited or chmodded by paper-rag, even
    when they happen to sit lexically below ``config_root``.
    """
    resolved = config.resolved_paths
    return app_owned_entries(
        config_root,
        db=resolved.db if not config.path_is_external("db") else None,
        chroma=resolved.chroma if not config.path_is_external("chroma") else None,
        raw_pdfs=(resolved.raw_pdfs if not config.path_is_external("raw_pdfs") else None),
        golden=resolved.golden if not config.path_is_external("golden") else None,
        reports=resolved.reports if not config.path_is_external("reports") else None,
        env_file=config_root / ".env",
    )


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
        if path.is_symlink():  # never chmod through a link, whatever the caller sent
            continue
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode == target:
            continue
        prefix = "would chmod " if dry_run else "chmod "
        report.append(f"{prefix}{path}: {oct(mode)} -> {oct(target)}")
        if not dry_run:
            path.chmod(target)
    return report
