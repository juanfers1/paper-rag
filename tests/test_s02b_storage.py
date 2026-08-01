"""S02B: canonical paths and private local storage.

Written red-first against main (cb55fe6): before S02B, path resolution was
per-consumer and nothing in ``src/`` set a file mode. Roadmap-required tests:
CWD-independent resolution, umask-proof owner-only creation, audit warn/refuse
without content exposure, and a dry-runnable migration that never touches
external paths.
"""

import logging
import os
import sqlite3
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml
from typer.testing import CliRunner

from paper_rag import cli, storage
from paper_rag.config import AppConfig
from paper_rag.core.vectorstore import VectorStore
from paper_rag.db.database import Database
from paper_rag.errors import ConfigError
from paper_rag.gui.app import _build_deps
from paper_rag.retrieval.signals import EmbeddingIndex

runner = CliRunner()

MINIMAL = """
providers:
  local: {type: openai-compatible, base_url: http://localhost:8000/v1, requires_api_key: false}
models:
  local/llama: {provider: local, retention_class: local-only}
tasks:
  ask: {models: [local/llama]}
  evaluation: {fallback_disabled: true}
"""

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX permission semantics")


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _write_config(directory: Path, extra: str = "") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    config = directory / "config.yaml"
    config.write_text(MINIMAL + extra)
    return config


# --- 1. canonical resolution -------------------------------------------------


def test_resolved_paths_identical_across_cwds(tmp_path: Path, monkeypatch) -> None:
    """Roadmap S02B: launching from different CWDs resolves identical paths."""
    config = _write_config(tmp_path / "proj")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    snapshots = []
    for cwd in (tmp_path / "proj", elsewhere):
        monkeypatch.chdir(cwd)
        resolved = AppConfig.load(config, env={}).resolved_paths
        snapshot = {name: getattr(resolved, name) for name in type(resolved).model_fields}
        assert all(p.is_absolute() for p in snapshot.values()), snapshot
        snapshots.append(snapshot)
    assert snapshots[0] == snapshots[1]


def test_resolved_paths_fail_closed_without_root(tmp_path: Path) -> None:
    """A config built without a file anchor refuses to guess against the CWD."""
    config = AppConfig.model_validate(yaml.safe_load(MINIMAL))
    with pytest.raises(ConfigError, match="config root"):
        _ = config.resolved_paths


def test_config_hash_ignores_machine_location(tmp_path: Path) -> None:
    """Anchoring must not leak into config_hash (provenance stays portable)."""
    a = AppConfig.load(_write_config(tmp_path / "a"), env={})
    b = AppConfig.load(_write_config(tmp_path / "b"), env={})
    assert a.config_hash == b.config_hash
    assert a.resolved_paths.db != b.resolved_paths.db


def test_missing_default_config_fails_without_bootstrap(tmp_path: Path, monkeypatch) -> None:
    """Wrong-CWD launch exits loudly and creates zero files (no second data tree)."""
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(cli.app, ["db", "migrate"])
    assert result.exit_code != 0
    assert list(tmp_path.iterdir()) == []


def test_no_module_joins_config_paths_directly() -> None:
    """Structural: ``config.paths`` is consumed only via ``resolved_paths``."""
    src_root = Path(cli.__file__).resolve().parent
    offenders = [
        path
        for path in sorted(src_root.rglob("*.py"))
        if path.name != "schema.py" and "config.paths." in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


# --- 2. private creation -----------------------------------------------------


@posix_only
def test_new_database_owner_only_under_open_umask(tmp_path: Path) -> None:
    """Roadmap S02B: under umask 022 the data tree is still created owner-only."""
    db_path = tmp_path / "data" / "test.sqlite3"
    previous = os.umask(0o022)
    try:
        database = Database(db_path)
        database.migrate()
        database.close()
    finally:
        os.umask(previous)
    assert _mode(db_path) == 0o600
    assert _mode(db_path.parent) == 0o700
    for sidecar in ("-wal", "-shm"):
        candidate = db_path.parent / (db_path.name + sidecar)
        if candidate.exists():
            assert _mode(candidate) & 0o077 == 0, candidate


@posix_only
def test_write_private_bytes_is_owner_only(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "a.pdf"
    previous = os.umask(0o022)
    try:
        storage.write_private_bytes(target, b"%PDF-1.4")
    finally:
        os.umask(previous)
    assert target.read_bytes() == b"%PDF-1.4"
    assert _mode(target) == 0o600
    assert _mode(target.parent) == 0o700


@posix_only
@pytest.mark.parametrize(
    ("client_patch", "constructor"),
    [
        (
            "paper_rag.core.vectorstore.chromadb.PersistentClient",
            lambda path, embedder: VectorStore(path, embedder),
        ),
        (
            "paper_rag.retrieval.signals.chromadb.PersistentClient",
            lambda path, embedder: EmbeddingIndex(path, embedder, "test"),
        ),
    ],
)
def test_chroma_directory_owner_only_under_open_umask(
    tmp_path: Path,
    client_patch: str,
    constructor: Callable[[Path, Any], object],
) -> None:
    """The real Chroma constructors must create their data directory as 0700."""
    path = tmp_path / "chroma"
    embedder = MagicMock()
    previous = os.umask(0o022)
    try:
        with patch(client_patch) as client:
            client.return_value.get_or_create_collection.return_value = MagicMock()
            constructor(path, embedder)
    finally:
        os.umask(previous)
    assert _mode(path) == 0o700


@posix_only
@pytest.mark.parametrize(
    ("client_patch", "constructor"),
    [
        (
            "paper_rag.core.vectorstore.chromadb.PersistentClient",
            lambda path, embedder: VectorStore(path, embedder, private_parent=False),
        ),
        (
            "paper_rag.retrieval.signals.chromadb.PersistentClient",
            lambda path, embedder: EmbeddingIndex(path, embedder, "test", private_parent=False),
        ),
    ],
)
def test_chroma_constructor_does_not_chmod_existing_external_directory(
    tmp_path: Path,
    client_patch: str,
    constructor: Callable[[Path, Any], object],
) -> None:
    """An absolute/operator-owned Chroma directory retains its selected mode."""
    path = tmp_path / "external-chroma"
    path.mkdir()
    path.chmod(0o755)
    with patch(client_patch) as client:
        client.return_value.get_or_create_collection.return_value = MagicMock()
        constructor(path, MagicMock())
    assert _mode(path) == 0o755


# --- 3. audit ----------------------------------------------------------------


@posix_only
def test_audit_matrix_and_no_content_exposure(tmp_path: Path, monkeypatch) -> None:
    secret = tmp_path / ".env"
    secret.write_text("API_KEY=TOPSECRETVALUE\n")

    secret.chmod(0o600)
    assert storage.audit([secret]) == []

    secret.chmod(0o644)
    (finding,) = storage.audit([secret])
    assert finding.severity == "warn"
    assert "TOPSECRETVALUE" not in finding.render()

    secret.chmod(0o666)
    (finding,) = storage.audit([secret])
    assert finding.severity == "refuse"
    assert "TOPSECRETVALUE" not in finding.render()

    secret.chmod(0o600)
    real_uid = os.getuid()
    monkeypatch.setattr(storage.os, "getuid", lambda: real_uid + 1)
    (finding,) = storage.audit([secret])
    assert finding.severity == "refuse"
    assert "not owned" in finding.reason


@posix_only
def test_runtime_refuses_group_writable_env(tmp_path: Path) -> None:
    config = _write_config(tmp_path)
    env_file = tmp_path / ".env"
    env_file.write_text("X=1\n")
    env_file.chmod(0o666)
    result = runner.invoke(cli.app, ["--config", str(config), "db", "migrate"])
    assert result.exit_code == 1
    assert "TOPSECRET" not in result.output  # never any contents; belt & braces
    assert "writable by" in result.output
    assert "group/other" in result.output


@posix_only
def test_gui_build_refuses_group_writable_db_before_open(tmp_path: Path) -> None:
    """The direct GUI operator boundary must audit before constructing Database."""
    config_path = _write_config(tmp_path)
    db_path = tmp_path / "data" / "paper_rag.sqlite3"
    db_path.parent.mkdir()
    db_path.touch()
    db_path.chmod(0o666)
    config = AppConfig.load(config_path, env={})

    with patch("paper_rag.gui.app.Database") as database:
        with pytest.raises(ConfigError, match="unsafe local storage.*writable by group/other"):
            _build_deps(
                config,
                project_dir=tmp_path,
                client_factory=lambda selected: {},
                env={},
                embedder=MagicMock(),
            )
        database.assert_not_called()


@posix_only
def test_gui_build_warns_for_group_readable_db_before_open(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The direct GUI boundary reports disclosure-class modes without secrets."""
    config_path = _write_config(tmp_path)
    db_path = tmp_path / "data" / "paper_rag.sqlite3"
    db_path.parent.mkdir()
    db_path.touch()
    db_path.chmod(0o644)
    config = AppConfig.load(config_path, env={})

    with (
        caplog.at_level(logging.WARNING, logger="paper_rag.gui.app"),
        patch("paper_rag.gui.app.Database", side_effect=RuntimeError("after audit")),
        pytest.raises(RuntimeError, match="after audit"),
    ):
        _build_deps(
            config,
            project_dir=tmp_path,
            client_factory=lambda selected: {},
            env={},
            embedder=MagicMock(),
        )
    assert "storage warning" in caplog.text
    assert str(db_path) in caplog.text


# --- 4. migration ------------------------------------------------------------


@posix_only
def test_migrate_permissions_dry_run_apply_and_external_untouched(tmp_path: Path) -> None:
    external = tmp_path / "external_pdfs"
    external.mkdir()
    loose_external = external / "keep.pdf"
    loose_external.write_bytes(b"%PDF-1.4 external")
    loose_external.chmod(0o644)

    project = tmp_path / "proj"
    config = _write_config(project, extra=f"paths: {{raw_pdfs: {external}}}\n")

    data = project / "data"
    data.mkdir()
    db_file = data / "paper_rag.sqlite3"
    sqlite3.connect(db_file).close()
    db_file.chmod(0o644)
    data.chmod(0o755)
    content_before = db_file.read_bytes()

    dry = runner.invoke(
        cli.app, ["--config", str(config), "storage", "migrate-permissions", "--dry-run"]
    )
    assert dry.exit_code == 0, dry.output
    assert "would chmod" in dry.output
    assert _mode(db_file) == 0o644  # dry-run mutated nothing

    apply = runner.invoke(cli.app, ["--config", str(config), "storage", "migrate-permissions"])
    assert apply.exit_code == 0, apply.output
    assert _mode(db_file) == 0o600
    assert _mode(data) == 0o700
    assert db_file.read_bytes() == content_before  # contents preserved
    assert _mode(loose_external) == 0o644  # external path never chmodded


@posix_only
def test_storage_audit_command_reports_and_exits(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    config = _write_config(project)
    data = project / "data"
    data.mkdir()
    db_file = data / "paper_rag.sqlite3"
    db_file.touch()
    db_file.chmod(0o666)
    result = runner.invoke(cli.app, ["--config", str(config), "storage", "audit"])
    assert result.exit_code == 1
    assert "refuse" in result.output


# --- 5. PR #16 re-review blockers (Sol) --------------------------------------


@posix_only
def test_migrate_ignores_dotdot_escape(tmp_path: Path) -> None:
    """A lexical `proj/../external` raw_pdfs path must never be chmodded."""
    external = tmp_path / "external"
    external.mkdir()
    victim = external / "keep.pdf"
    victim.write_bytes(b"%PDF-1.4")
    victim.chmod(0o644)
    external.chmod(0o755)

    project = tmp_path / "proj"
    escape = f"{project}/../external"
    config = _write_config(project, extra=f"paths: {{raw_pdfs: {escape}}}\n")

    result = runner.invoke(cli.app, ["--config", str(config), "storage", "migrate-permissions"])
    assert result.exit_code == 0, result.output
    assert _mode(victim) == 0o644
    assert _mode(external) == 0o755


@posix_only
def test_migrate_never_follows_symlinks(tmp_path: Path) -> None:
    """A symlinked raw_pdfs dir (or entry inside it) must never be chmodded through."""
    target_dir = tmp_path / "elsewhere"
    target_dir.mkdir()
    target_file = target_dir / "t.pdf"
    target_file.write_bytes(b"%PDF-1.4")
    target_file.chmod(0o644)
    target_dir.chmod(0o755)

    project = tmp_path / "proj"
    config = _write_config(project)
    data = project / "data"
    data.mkdir()
    (data / "raw_pdfs").symlink_to(target_dir)

    result = runner.invoke(cli.app, ["--config", str(config), "storage", "migrate-permissions"])
    assert result.exit_code == 1
    assert "escapes config root" in result.output
    assert _mode(target_dir) == 0o755
    assert _mode(target_file) == 0o644


@posix_only
def test_write_private_replaces_loose_and_symlinked_targets(tmp_path: Path) -> None:
    """Existing loose files end 0600; symlinks are replaced, never written through."""
    loose = tmp_path / "f.pdf"
    loose.write_bytes(b"old")
    loose.chmod(0o644)
    storage.write_private_bytes(loose, b"new")
    assert loose.read_bytes() == b"new"
    assert _mode(loose) == 0o600

    victim = tmp_path / "victim.bin"
    victim.write_bytes(b"victim")
    link = tmp_path / "link.pdf"
    link.symlink_to(victim)
    storage.write_private_bytes(link, b"payload")
    assert victim.read_bytes() == b"victim"  # external target untouched
    assert not link.is_symlink()
    assert link.read_bytes() == b"payload"
    assert _mode(link) == 0o600


def test_resolved_lean_project_dir_cwd_independent(tmp_path: Path, monkeypatch) -> None:
    """Roadmap S02B: the Lean path resolves identically from any CWD."""
    config = _write_config(
        tmp_path / "proj", extra="formalization: {lean_project_dir: lean-proj}\n"
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    resolved = []
    for cwd in (tmp_path / "proj", elsewhere):
        monkeypatch.chdir(cwd)
        lean_dir = AppConfig.load(config, env={}).resolved_lean_project_dir
        assert lean_dir is not None and lean_dir.is_absolute()
        resolved.append(lean_dir)
    assert resolved[0] == resolved[1]

    absolute = tmp_path / "abs-lean"
    config2 = _write_config(
        tmp_path / "proj2", extra=f"formalization: {{lean_project_dir: {absolute}}}\n"
    )
    assert AppConfig.load(config2, env={}).resolved_lean_project_dir == absolute
    config3 = _write_config(tmp_path / "proj3")
    assert AppConfig.load(config3, env={}).resolved_lean_project_dir is None


def test_lean_consumers_use_resolved_property() -> None:
    """Structural: CLI and GUI resolve the Lean dir via the single property."""
    src_root = Path(cli.__file__).resolve().parent
    for relative in ("cli.py", "gui/deps.py"):
        text = (src_root / relative).read_text(encoding="utf-8")
        assert "resolved_lean_project_dir" in text, relative


@posix_only
def test_ensure_private_dir_intermediate_parents_owner_only(tmp_path: Path) -> None:
    """Recursive creation must not leave 0755 intermediate parents (umask 022)."""
    previous = os.umask(0o022)
    try:
        storage.ensure_private_dir(tmp_path / "a" / "b" / "c")
    finally:
        os.umask(previous)
    for part in ("a", "a/b", "a/b/c"):
        assert _mode(tmp_path / part) == 0o700, part


def test_exports_and_reports_use_private_writes() -> None:
    """Structural: operator-facing exports/reports never use bare write_text."""
    src_root = Path(cli.__file__).resolve().parent
    for relative in (
        "cli.py",
        "segmentation/review.py",
        "eval/blind_review.py",
        "eval/migrate_golden.py",
    ):
        text = (src_root / relative).read_text(encoding="utf-8")
        assert ".write_text(" not in text, relative


@posix_only
def test_write_private_text_owner_only(tmp_path: Path) -> None:
    target = tmp_path / "report.md"
    previous = os.umask(0o022)
    try:
        storage.write_private_text(target, "# ok\n")
    finally:
        os.umask(previous)
    assert target.read_text() == "# ok\n"
    assert _mode(target) == 0o600


# --- 6. external creation boundary + complete migration (Sol re-review 2) ----


@posix_only
def test_relative_db_escape_refused_before_mutation(tmp_path: Path) -> None:
    """Relative app-owned storage may not escape the canonical config root."""
    project = tmp_path / "proj"
    external = tmp_path / "external"
    external.mkdir()
    external.chmod(0o755)
    config = _write_config(project, extra="paths: {db: ../external/escaped.sqlite3}\n")

    result = runner.invoke(cli.app, ["--config", str(config), "db", "migrate"])

    assert result.exit_code == 1
    assert "escapes config root" in result.output
    assert not (external / "escaped.sqlite3").exists()
    assert _mode(external) == 0o755


@posix_only
def test_absolute_external_db_parent_mode_untouched(tmp_path: Path) -> None:
    """An absolute DB path may create its DB, but never chmod its external parent."""
    project = tmp_path / "proj"
    external = tmp_path / "external"
    external.mkdir()
    external.chmod(0o755)
    db_path = external / "external.sqlite3"
    config = _write_config(project, extra=f"paths: {{db: {db_path}}}\n")

    result = runner.invoke(cli.app, ["--config", str(config), "db", "migrate"])

    assert result.exit_code == 0, result.output
    assert _mode(external) == 0o755
    assert _mode(db_path) == 0o600


@posix_only
def test_operator_output_parent_mode_untouched(tmp_path: Path) -> None:
    """Explicit report destinations are external; only the new file becomes private."""
    project = tmp_path / "proj"
    config = _write_config(project)
    external = tmp_path / "shared-reports"
    external.mkdir()
    external.chmod(0o755)
    report = external / "socratic.md"

    result = runner.invoke(
        cli.app,
        ["--config", str(config), "socratic", "report", "--output", str(report)],
    )

    assert result.exit_code == 0, result.output
    assert _mode(external) == 0o755
    assert _mode(report) == 0o600


@posix_only
def test_migrate_includes_relative_golden_and_report_trees(tmp_path: Path) -> None:
    """Existing configured app-owned artifacts are audited and tightened recursively."""
    project = tmp_path / "proj"
    config = _write_config(project)
    golden = project / "data" / "golden" / "old.jsonl"
    report = project / "reports" / "old.md"
    golden.parent.mkdir(parents=True)
    report.parent.mkdir()
    golden.write_text("golden-secret\n")
    report.write_text("report-secret\n")
    for path in (golden.parent, report.parent):
        path.chmod(0o755)
    for path in (golden, report):
        path.chmod(0o644)
    contents = {path: path.read_bytes() for path in (golden, report)}

    audit = runner.invoke(cli.app, ["--config", str(config), "storage", "audit"])
    assert audit.exit_code == 0, audit.output
    compact_audit = "".join(audit.output.split())
    assert "old.jsonl" in compact_audit
    assert "old.md" in compact_audit

    result = runner.invoke(cli.app, ["--config", str(config), "storage", "migrate-permissions"])

    assert result.exit_code == 0, result.output
    for path in (golden.parent, report.parent):
        assert _mode(path) == 0o700
    for path in (golden, report):
        assert _mode(path) == 0o600
        assert path.read_bytes() == contents[path]


@posix_only
def test_migrate_excludes_absolute_golden_and_report_trees(tmp_path: Path) -> None:
    """Absolute YAML paths stay external even when they happen to be below config_root."""
    project = tmp_path / "proj"
    project.mkdir()
    external_golden = project / "owner-external-golden"
    external_reports = project / "owner-external-reports"
    external_golden.mkdir()
    external_reports.mkdir()
    golden = external_golden / "keep.jsonl"
    report = external_reports / "keep.md"
    golden.write_text("golden\n")
    report.write_text("report\n")
    for path in (external_golden, external_reports):
        path.chmod(0o755)
    for path in (golden, report):
        path.chmod(0o644)
    config = _write_config(
        project,
        extra=(f"paths:\n  golden: {external_golden}\n  reports: {external_reports}\n"),
    )

    result = runner.invoke(cli.app, ["--config", str(config), "storage", "migrate-permissions"])

    assert result.exit_code == 0, result.output
    for path in (external_golden, external_reports):
        assert _mode(path) == 0o755
    for path in (golden, report):
        assert _mode(path) == 0o644
