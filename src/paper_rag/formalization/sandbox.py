"""Lean diagnostics, toolchain provenance, and deterministic test compiler.

ADR-053 removed the former host subprocess "sandbox": model-generated Lean may execute only via
``formalization.oci``.  This module deliberately contains no process-launch primitive.  Parsed
stdout remains diagnostic-only; S05 verification consumes the out-of-band structured audit.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from paper_rag.config import content_hash, stable_hash
from paper_rag.domain.proof_audit import (
    ProofAuditEnvelope,
    ProofAuditResult,
    ProofAuditStatus,
)
from paper_rag.errors import LeanToolchainError
from paper_rag.formalization.lean import CompileRequest, CompileResult
from paper_rag.formalization.statements import first_declaration_name


def resolve_toolchain_id(project_dir: Path) -> str:
    """ADR-030 identity: pinned toolchain content plus the Lake manifest hash."""

    toolchain_file = project_dir / "lean-toolchain"
    manifest_file = project_dir / "lake-manifest.json"
    try:
        if toolchain_file.is_symlink() or manifest_file.is_symlink():
            raise OSError("toolchain provenance files must not be symlinks")
        content = toolchain_file.read_text(encoding="utf-8").strip()
        manifest = manifest_file.read_bytes()
    except OSError as exc:
        raise LeanToolchainError(
            f"cannot read pinned toolchain files under {project_dir}: {exc}"
        ) from exc
    return f"{content}#{content_hash(manifest)[:12]}"


def parse_lean_output(
    stdout: str,
    stderr: str,
    *,
    declaration_name: str | None,
    exit_code: int,
) -> tuple[bool, int, list[str]]:
    """Derive diagnostics only; these values never complete a proof audit."""

    combined = f"{stdout}\n{stderr}"
    if declaration_name is None:
        target_exists = False
    elif (
        f"unknown constant '{declaration_name}'" in combined
        or f"unknown identifier '{declaration_name}'" in combined
    ):
        target_exists = False
    else:
        target_exists = exit_code == 0
    unsolved_goals = len(re.findall(r"unsolved goals", combined))
    matches = re.findall(r"depends on axioms:\s*\[([^\]]*)\]", combined)
    axioms = [item.strip() for item in matches[-1].split(",") if item.strip()] if matches else []
    return target_exists, unsolved_goals, axioms


class FakeLeanCompiler:
    """Deterministic compiler for tests. It never constructs an execution backend."""

    def __init__(
        self,
        *,
        exit_code: int = 0,
        timed_out: bool = False,
        target_declaration_exists: bool = True,
        unsolved_goals: int = 0,
        transitive_axioms: Sequence[str] = ("sorryAx",),
        stdout: str = "",
        stderr: str = "",
        duration_ms: int = 1,
        trusted_audit: bool = False,
    ) -> None:
        self._exit_code = exit_code
        self._timed_out = timed_out
        self._target_declaration_exists = target_declaration_exists
        self._unsolved_goals = unsolved_goals
        self._transitive_axioms = list(transitive_axioms)
        self._stdout = stdout
        self._stderr = stderr
        self._duration_ms = duration_ms
        self._trusted_audit = trusted_audit
        self.requests: list[CompileRequest] = []

    def compile(self, request: CompileRequest) -> CompileResult:
        self.requests.append(request)
        compiler_attempt_id = f"fake-compile-{len(self.requests)}"
        source_hash = stable_hash(request.lean_source)
        artifact_hash = stable_hash(
            {"compiled_source_hash": source_hash, "toolchain_id": request.toolchain_id}
        )
        target = first_declaration_name(request.lean_source)
        proof_audit = ProofAuditResult()
        audit_attempt_id: str | None = None
        if self._trusted_audit and target is not None:
            audit_attempt_id = f"fake-audit-{len(self.requests)}"
            proof_audit = ProofAuditResult(
                status=ProofAuditStatus.COMPLETE,
                envelopes=[
                    ProofAuditEnvelope(
                        audit_attempt_id=audit_attempt_id,
                        compiler_attempt_id=compiler_attempt_id,
                        target_declaration=target,
                        submitted_source_hash=source_hash,
                        compiled_source_hash=source_hash,
                        compiled_artifact_hash=artifact_hash,
                        toolchain_id=request.toolchain_id,
                        transitive_axioms=list(self._transitive_axioms),
                    ).model_dump(mode="json")
                ],
            )
        return CompileResult(
            exit_code=self._exit_code,
            timed_out=self._timed_out,
            target_declaration_exists=self._target_declaration_exists,
            unsolved_goals=self._unsolved_goals,
            transitive_axioms=list(self._transitive_axioms),
            compiled_source_hash=source_hash,
            compiler_attempt_id=compiler_attempt_id,
            audit_attempt_id=audit_attempt_id,
            compiled_artifact_hash=artifact_hash,
            proof_audit=proof_audit,
            stdout=self._stdout,
            stderr=self._stderr,
            duration_ms=self._duration_ms,
        )
