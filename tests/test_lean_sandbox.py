from __future__ import annotations

from pathlib import Path

import pytest

from paper_rag.config import stable_hash
from paper_rag.domain.proof_audit import ProofAuditStatus
from paper_rag.errors import LeanToolchainError
from paper_rag.formalization.lean import CompileRequest
from paper_rag.formalization.sandbox import (
    FakeLeanCompiler,
    parse_lean_output,
    resolve_toolchain_id,
)

TOOLCHAIN = "leanprover/lean4:v4.25.0"
SORRY_SOURCE = "theorem foo : True := by sorry"


def make_project(
    tmp_path: Path,
    *,
    toolchain: str = TOOLCHAIN,
    manifest: bytes = b'{"version": 7, "packages": []}',
) -> Path:
    (tmp_path / "lean-toolchain").write_text(toolchain + "\n", encoding="utf-8")
    (tmp_path / "lake-manifest.json").write_bytes(manifest)
    return tmp_path


def test_resolve_toolchain_id_is_deterministic_and_manifest_sensitive(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    first = resolve_toolchain_id(project)
    assert first == resolve_toolchain_id(project)
    assert first.startswith(TOOLCHAIN + "#")
    (project / "lake-manifest.json").write_bytes(b'{"version": 7, "packages": [{"x": 1}]}')
    assert resolve_toolchain_id(project) != first


def test_resolve_toolchain_id_missing_or_symlinked_files_raise(tmp_path: Path) -> None:
    with pytest.raises(LeanToolchainError):
        resolve_toolchain_id(tmp_path)
    real = tmp_path / "real-toolchain"
    real.write_text(TOOLCHAIN, encoding="utf-8")
    (tmp_path / "lean-toolchain").symlink_to(real)
    (tmp_path / "lake-manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(LeanToolchainError, match="symlink"):
        resolve_toolchain_id(tmp_path)


def test_parse_lean_output_is_diagnostic_only() -> None:
    exists, unsolved, axioms = parse_lean_output(
        "'foo' depends on axioms: [propext, sorryAx]",
        "error: unsolved goals\n⊢ p",
        declaration_name="foo",
        exit_code=1,
    )
    assert exists is False
    assert unsolved == 1
    assert axioms == ["propext", "sorryAx"]


def test_parse_lean_output_uses_last_marker_but_missing_is_empty_diagnostic() -> None:
    _, _, axioms = parse_lean_output(
        "'decoy' depends on axioms: []\n'target' depends on axioms: [sorryAx]",
        "",
        declaration_name="target",
        exit_code=0,
    )
    assert axioms == ["sorryAx"]
    assert parse_lean_output("", "", declaration_name="target", exit_code=0)[2] == []


def test_fake_lean_compiler_default_audit_is_incomplete_and_records_requests() -> None:
    fake = FakeLeanCompiler()
    request = CompileRequest(
        session_id="s",
        lean_source=SORRY_SOURCE,
        toolchain_id="x",
        timeout_s=1,
        memory_cap_gb=1,
    )
    result = fake.compile(request)
    assert result.proof_audit.status is ProofAuditStatus.INCOMPLETE
    assert result.proof_audit.envelopes == []
    assert result.compiled_source_hash == stable_hash(request.lean_source)
    assert fake.requests == [request]


def test_fake_lean_compiler_trusted_audit_is_explicit_opt_in() -> None:
    fake = FakeLeanCompiler(transitive_axioms=(), trusted_audit=True)
    request = CompileRequest(
        session_id="s",
        lean_source="theorem foo : True := by trivial",
        toolchain_id="x",
        timeout_s=1,
        memory_cap_gb=1,
    )
    result = fake.compile(request)
    assert result.proof_audit.status is ProofAuditStatus.COMPLETE
    assert result.proof_audit.envelopes[0]["transitive_axioms"] == []
