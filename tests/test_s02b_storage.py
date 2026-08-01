"""S02B: canonical paths and private local storage.

Written red-first against main (cb55fe6): before S02B, path resolution was
per-consumer and nothing in ``src/`` set a file mode. Roadmap-required tests:
CWD-independent resolution, umask-proof owner-only creation, audit warn/refuse
without content exposure, and a dry-runnable migration that never touches
external paths.
"""

import os
import sqlite3
import stat
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from paper_rag import cli, storage
from paper_rag.config import AppConfig
from paper_rag.db.database import Database
from paper_rag.errors import ConfigError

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
    assert "writable by group/other" in result.output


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
