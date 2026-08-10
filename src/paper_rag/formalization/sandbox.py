"""Sandboxed Lean compilation (F3, ADR-030 & ADR-033).

This is the first PR-4 code that runs untrusted, model-generated Lean. Every property here
exists because the source is untrusted: a hard wall-clock timeout with SIGKILL, CPU/memory
rlimits, network denial, a minimal fixed environment, and refusal to run against anything but
the pinned, owner-provisioned toolchain.

The engine (F4), never a model, drives this compiler (ADR-032). Nothing here gates on axioms or
`sorryAx`; an elaborated statement is not a verified proof (spec §4.1). Transitive axioms are
merely collected for traceability and the future proof path.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from paper_rag.config import content_hash, stable_hash
from paper_rag.config.schema import FormalizationConfig
from paper_rag.domain.proof_audit import (
    ProofAuditEnvelope,
    ProofAuditResult,
    ProofAuditStatus,
)
from paper_rag.errors import LeanToolchainError
from paper_rag.formalization.lean import CompileRequest, CompileResult
from paper_rag.formalization.statements import first_declaration_name

logger = logging.getLogger(__name__)

# A permissive sandbox-exec profile that denies only outbound network (macOS).
_DENY_NET_PROFILE = "(version 1)(allow default)(deny network*)"

_SYSTEM_PATH_DIRS = ("/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")

_memory_warned = False


@dataclass(frozen=True)
class LeanSandboxSettings:
    """Host/project facts the compiler needs. Per-run limits ride on the CompileRequest."""

    project_dir: Path
    toolchain: str
    network_disabled: bool = True
    refuse_if_toolchain_absent: bool = True
    lake_bin: str = "lake"

    @classmethod
    def from_config(
        cls, formalization: FormalizationConfig, project_dir: Path
    ) -> LeanSandboxSettings:
        return cls(
            project_dir=project_dir,
            toolchain=formalization.lean_toolchain,
            network_disabled=formalization.network_disabled,
            refuse_if_toolchain_absent=formalization.refuse_if_toolchain_absent,
        )


@dataclass(frozen=True)
class _RawRun:
    exit_code: int | None
    timed_out: bool
    stdout: str
    stderr: str
    duration_ms: int


def resolve_toolchain_id(project_dir: Path) -> str:
    """ADR-030 identity: pinned `lean-toolchain` content plus a hash of `lake-manifest.json`."""

    toolchain_file = project_dir / "lean-toolchain"
    manifest_file = project_dir / "lake-manifest.json"
    try:
        content = toolchain_file.read_text(encoding="utf-8").strip()
        manifest = manifest_file.read_bytes()
    except OSError as exc:
        raise LeanToolchainError(
            f"cannot read pinned toolchain files under {project_dir}: {exc}"
        ) from exc
    return f"{content}#{content_hash(manifest)[:12]}"


def toolchain_available(settings: LeanSandboxSettings) -> bool:
    """True only when the pinned toolchain is present and matches the configured version."""

    project_dir = settings.project_dir
    if not project_dir.is_dir():
        return False
    toolchain_file = project_dir / "lean-toolchain"
    manifest_file = project_dir / "lake-manifest.json"
    if not toolchain_file.is_file() or not manifest_file.is_file():
        return False
    try:
        if toolchain_file.read_text(encoding="utf-8").strip() != settings.toolchain:
            return False
    except OSError:
        return False
    return shutil.which(settings.lake_bin) is not None


def build_network_prefix(
    network_disabled: bool,
    *,
    platform: str | None = None,
    which: Callable[[str], str | None] | None = None,
) -> list[str]:
    """argv prefix that denies outbound network, or [] when no mechanism is available.

    `platform`/`which` are injectable for testing; the CPU rlimit backstop in `run_sandboxed`
    applies regardless of what this returns.
    """

    if not network_disabled:
        return []
    platform = sys.platform if platform is None else platform
    which = shutil.which if which is None else which
    if platform.startswith("linux"):
        if which("unshare") is not None:
            return ["unshare", "--net", "--"]
    elif platform == "darwin":
        if which("sandbox-exec") is not None:
            return ["sandbox-exec", "-p", _DENY_NET_PROFILE]
    logger.warning(
        "no OS network-isolation mechanism available on %s; relying on CPU rlimit backstop",
        platform,
    )
    return []


def _limit_preexec(timeout_s: int, memory_cap_gb: int) -> Callable[[], None]:
    """Return a POSIX preexec_fn that applies the CPU (always) and memory (best-effort) rlimits."""

    import resource

    cpu_seconds = max(1, timeout_s + 1)
    memory_bytes = memory_cap_gb * 1024**3

    def apply_limits() -> None:  # pragma: no cover - runs in the forked child before exec
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        as_limit = getattr(resource, "RLIMIT_AS", None)
        if as_limit is not None:
            try:
                resource.setrlimit(as_limit, (memory_bytes, memory_bytes))
            except (ValueError, OSError):
                # macOS rejects process-wide address-space limits (ADR-033); degrade quietly
                # here (the parent has already logged) rather than failing the exec.
                pass

    return apply_limits


def _maybe_warn_memory_best_effort() -> None:
    global _memory_warned
    if sys.platform == "darwin" and not _memory_warned:
        logger.warning(
            "memory cap is best-effort on macOS (RLIMIT_AS may be rejected); "
            "Linux enforcement is exact"
        )
        _memory_warned = True


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


def run_sandboxed(
    argv: Sequence[str],
    *,
    cwd: str,
    env: dict[str, str],
    timeout_s: int,
    memory_cap_gb: int,
    network_disabled: bool,
) -> _RawRun:
    """Run `argv` under the ADR-033 limits. Command-agnostic so it is testable without Lean."""

    _maybe_warn_memory_best_effort()
    full_argv = build_network_prefix(network_disabled) + list(argv)
    start = time.perf_counter()
    proc = subprocess.Popen(
        full_argv,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        preexec_fn=_limit_preexec(timeout_s, memory_cap_gb),
    )
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_process_group(proc)
        stdout, stderr = proc.communicate()
    duration_ms = int((time.perf_counter() - start) * 1000)
    return _RawRun(
        exit_code=proc.returncode,
        timed_out=timed_out,
        stdout=stdout or "",
        stderr=stderr or "",
        duration_ms=duration_ms,
    )


def parse_lean_output(
    stdout: str,
    stderr: str,
    *,
    declaration_name: str | None,
    exit_code: int,
) -> tuple[bool, int, list[str]]:
    """Derive (target_declaration_exists, unsolved_goals, transitive_axioms) from output."""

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
    axioms_matches = re.findall(r"depends on axioms:\s*\[([^\]]*)\]", combined)
    transitive_axioms = (
        [item.strip() for item in axioms_matches[-1].split(",") if item.strip()]
        if axioms_matches
        else []
    )
    return target_exists, unsolved_goals, transitive_axioms


class FakeLeanCompiler:
    """Deterministic LeanCompiler for tests — no real Lean. Records the requests it received."""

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


# Signature of the injectable process runner (defaults to run_sandboxed).
Runner = Callable[..., _RawRun]


class SubprocessLeanCompiler:
    """Runs untrusted Lean in the ADR-033 sandbox against the pinned toolchain (ADR-030)."""

    def __init__(self, settings: LeanSandboxSettings, *, runner: Runner = run_sandboxed) -> None:
        self._settings = settings
        self._runner = runner

    def compile(self, request: CompileRequest) -> CompileResult:
        settings = self._settings
        if not toolchain_available(settings):
            if settings.refuse_if_toolchain_absent:
                raise LeanToolchainError(
                    f"pinned Lean toolchain {settings.toolchain!r} is unavailable under "
                    f"{settings.project_dir}; refusing to run (ADR-030)"
                )
            raise LeanToolchainError(  # refuse_if_toolchain_absent is Literal[True] by config
                "toolchain unavailable and refusal disabled is not a supported configuration"
            )
        actual_id = resolve_toolchain_id(settings.project_dir)
        if request.toolchain_id != actual_id:
            raise LeanToolchainError(
                f"request toolchain_id {request.toolchain_id!r} does not match the host "
                f"toolchain {actual_id!r}; refusing to attribute a result to the wrong toolchain"
            )

        lake_bin = shutil.which(settings.lake_bin)
        if lake_bin is None:  # pragma: no cover - toolchain_available already checked this
            raise LeanToolchainError(f"lake binary {settings.lake_bin!r} not found on PATH")

        declaration_name = first_declaration_name(request.lean_source)
        source = request.lean_source
        if declaration_name is not None:
            source = f"{source}\n\n#print axioms {declaration_name}\n"

        scratch = settings.project_dir / f"_paper_rag_elab_{uuid.uuid4().hex}.lean"
        try:
            scratch.write_text(source, encoding="utf-8")
            argv = [lake_bin, "env", "lean", str(scratch)]
            raw = self._runner(
                argv,
                cwd=str(settings.project_dir),
                env=self._minimal_env(lake_bin),
                timeout_s=request.timeout_s,
                memory_cap_gb=request.memory_cap_gb,
                network_disabled=settings.network_disabled,
            )
        finally:
            try:
                scratch.unlink()
            except FileNotFoundError:
                pass

        exit_code = raw.exit_code if raw.exit_code is not None else -1
        target_exists, unsolved_goals, transitive_axioms = parse_lean_output(
            raw.stdout, raw.stderr, declaration_name=declaration_name, exit_code=exit_code
        )
        compiler_attempt_id = uuid.uuid4().hex
        return CompileResult(
            exit_code=exit_code,
            timed_out=raw.timed_out,
            target_declaration_exists=target_exists,
            unsolved_goals=unsolved_goals,
            transitive_axioms=transitive_axioms,
            compiled_source_hash=stable_hash(request.lean_source),
            compiler_attempt_id=compiler_attempt_id,
            compiled_artifact_hash=None,
            proof_audit=ProofAuditResult(
                status=ProofAuditStatus.INCOMPLETE,
                detail="trusted proof-audit backend is unavailable until S06",
            ),
            stdout=raw.stdout,
            stderr=raw.stderr,
            duration_ms=raw.duration_ms,
        )

    def _minimal_env(self, lake_bin: str) -> dict[str, str]:
        """Only HOME and a PATH of the toolchain bin plus standard system dirs (ADR-033)."""

        bin_dir = os.path.dirname(lake_bin)
        path_dirs = ([bin_dir] if bin_dir else []) + list(_SYSTEM_PATH_DIRS)
        return {"HOME": os.environ.get("HOME", ""), "PATH": os.pathsep.join(path_dirs)}
