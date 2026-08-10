"""Digest-pinned, fail-closed OCI execution for hostile Lean source (ADR-053).

The owner project is provenance input only and is never mounted.  Each attempt stages one
generated file in a fresh private directory, mounts only that file, and runs compile and audit in
separate containers.  The audit container receives only the stopped compiler's artifact copy; the
host constructs the S05 envelope from strict audit JSON plus facts the candidate cannot choose.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from paper_rag.config import content_hash, stable_hash
from paper_rag.config.schema import FormalizationConfig
from paper_rag.domain.proof_audit import ProofAuditEnvelope, ProofAuditResult, ProofAuditStatus
from paper_rag.errors import LeanToolchainError
from paper_rag.formalization.lean import CompileRequest, CompileResult
from paper_rag.formalization.sandbox import parse_lean_output, resolve_toolchain_id
from paper_rag.formalization.statements import first_declaration_name

_DIGEST_IMAGE = re.compile(r"^(?:[^\s@]+@)?sha256:[0-9a-f]{64}$")
_COMPILE_ENTRYPOINT = "/opt/paper-rag/bin/compile"
_AUDIT_ENTRYPOINT = "/opt/paper-rag/bin/audit"
_SOURCE_IN_CONTAINER = "/input/Candidate.lean"
_ARTIFACT_IN_CONTAINER = "/output/Candidate.olean"
_AUDIT_ARTIFACT_IN_CONTAINER = "/input/Candidate.olean"


class ConfinedExecutionPolicy(BaseModel):
    """Hard ceilings from roadmap S06; callers may select only equal or lower limits."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    timeout_s: float = Field(default=60, gt=0, le=60)
    memory_cap_gb: int = Field(default=4, gt=0, le=4)
    pids_limit: int = Field(default=64, gt=0, le=64)
    output_cap_bytes: int = Field(default=4 * 1024 * 1024, gt=0, le=4 * 1024 * 1024)
    scratch_mb: int = Field(default=256, gt=0, le=256)
    nofile_limit: int = Field(default=256, gt=0, le=256)
    cpus: float = Field(default=1.0, gt=0, le=1.0)


@dataclass(frozen=True)
class OciLeanSettings:
    """Operator-owned OCI/toolchain facts. The project is never passed to the container."""

    project_dir: Path
    toolchain: str
    image: str
    policy: ConfinedExecutionPolicy
    runtime: str = "docker"

    def __post_init__(self) -> None:
        if self.runtime != "docker":
            raise ValueError("only the Docker-compatible 'docker' OCI runtime is supported")
        validate_digest_pinned_image(self.image)

    @classmethod
    def from_config(cls, formalization: FormalizationConfig, project_dir: Path) -> OciLeanSettings:
        image = formalization.lean_oci_image
        if image is None:
            raise LeanToolchainError(
                "formalization.lean_oci_image must name a locally provisioned digest-pinned image"
            )
        return cls(
            project_dir=project_dir,
            toolchain=formalization.lean_toolchain,
            image=image,
            runtime=formalization.lean_oci_runtime,
            policy=ConfinedExecutionPolicy(
                timeout_s=formalization.elab_timeout_s,
                memory_cap_gb=formalization.memory_cap_gb,
                pids_limit=formalization.pids_limit,
                output_cap_bytes=formalization.output_cap_bytes,
                scratch_mb=formalization.scratch_mb,
                nofile_limit=formalization.nofile_limit,
                cpus=formalization.cpu_limit,
            ),
        )


@dataclass(frozen=True)
class ConfinedExecutionRequest:
    image: str
    entrypoint: str
    args: tuple[str, ...]
    staging_root: Path
    approved_names: frozenset[str]
    input_file: Path
    input_container_path: str
    output_file: Path | None
    output_container_path: str | None
    timeout_s: float
    memory_cap_gb: int
    pids_limit: int
    output_cap_bytes: int
    scratch_mb: int
    nofile_limit: int
    cpus: float
    cancel_event: threading.Event


@dataclass(frozen=True)
class ConfinedExecutionResult:
    exit_code: int
    timed_out: bool
    cancelled: bool
    output_truncated: bool
    stdout: str
    stderr: str
    duration_ms: int


class LeanExecutionBackend(Protocol):
    """Reusable hostile-code backend. Implementations may not execute on the host."""

    def execute(self, request: ConfinedExecutionRequest) -> ConfinedExecutionResult: ...


class _AuditPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_declaration: str = Field(min_length=1)
    transitive_axioms: list[str]


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result


def validate_digest_pinned_image(image: str) -> None:
    if not _DIGEST_IMAGE.fullmatch(image):
        raise ValueError("Lean OCI image must be pinned by a full lowercase sha256 digest")


def resolve_confined_toolchain_id(settings: OciLeanSettings) -> str:
    """Bind the old manifest identity to the exact OCI image digest."""

    project_id = resolve_toolchain_id(settings.project_dir)
    configured = (settings.project_dir / "lean-toolchain").read_text(encoding="utf-8").strip()
    if configured != settings.toolchain:
        raise LeanToolchainError(
            f"configured Lean toolchain {settings.toolchain!r} does not match "
            f"{configured!r} in {settings.project_dir / 'lean-toolchain'}"
        )
    digest = settings.image.rsplit("sha256:", 1)[1]
    return f"{project_id}@sha256:{digest}"


def resolve_configured_toolchain_id(formalization: FormalizationConfig, project_dir: Path) -> str:
    """Resolve OCI-bound identity; retain the old identity only for injected test fakes."""

    if formalization.lean_oci_image is None:
        return resolve_toolchain_id(project_dir)
    return resolve_confined_toolchain_id(OciLeanSettings.from_config(formalization, project_dir))


def verify_staged_tree(root: Path, approved_names: set[str]) -> None:
    """Refuse links, special files, escapes, or any entry absent from the exact manifest."""

    root = root.resolve(strict=True)
    actual = {path.name for path in root.iterdir()}
    if actual != approved_names:
        raise LeanToolchainError(
            f"staging tree contains unapproved entries: expected {sorted(approved_names)}, "
            f"found {sorted(actual)}"
        )
    for path in root.iterdir():
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            raise LeanToolchainError(f"staging symlink is forbidden: {path.name}")
        if not stat.S_ISREG(mode):
            raise LeanToolchainError(f"staging entry is not a regular file: {path.name}")
        if not path.resolve(strict=True).is_relative_to(root):
            raise LeanToolchainError(f"staging entry escapes its root: {path.name}")


def _private_stage() -> tempfile.TemporaryDirectory[str]:
    return tempfile.TemporaryDirectory(prefix="paper-rag-lean-")


def _write_manifest(root: Path, entries: dict[str, str]) -> None:
    (root / "manifest.json").write_text(
        json.dumps({"version": 1, "entries": entries}, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )


class OciLeanCompiler:
    """Compile hostile Lean and audit the stopped artifact in a second OCI container."""

    def __init__(self, settings: OciLeanSettings, *, backend: LeanExecutionBackend) -> None:
        self._settings = settings
        self._backend = backend
        self._cancel_event = threading.Event()
        self.toolchain_id = resolve_confined_toolchain_id(settings)

    def cancel(self) -> None:
        """Request cancellation; the backend kills the whole container cgroup."""

        self._cancel_event.set()

    def compile(self, request: CompileRequest) -> CompileResult:
        self._cancel_event.clear()
        attempt_deadline = time.monotonic() + request.timeout_s
        policy = self._settings.policy
        if request.timeout_s > policy.timeout_s:
            raise LeanToolchainError("requested timeout exceeds the confined execution ceiling")
        if request.memory_cap_gb > policy.memory_cap_gb:
            raise LeanToolchainError("requested memory exceeds the confined execution ceiling")
        if request.toolchain_id != self.toolchain_id:
            raise LeanToolchainError(
                f"request toolchain_id {request.toolchain_id!r} does not match confined "
                f"toolchain {self.toolchain_id!r}"
            )

        source_hash = stable_hash(request.lean_source)
        target = first_declaration_name(request.lean_source)
        compiler_attempt_id = uuid.uuid4().hex

        with _private_stage() as compile_dir_raw:
            compile_dir = Path(compile_dir_raw)
            source_path = compile_dir / "Candidate.lean"
            source_path.write_text(request.lean_source, encoding="utf-8")
            source_path.chmod(0o444)
            artifact_path = compile_dir / "Candidate.olean"
            artifact_path.touch(mode=0o666)
            artifact_path.chmod(0o666)
            _write_manifest(
                compile_dir,
                {"Candidate.lean": source_hash, "Candidate.olean": content_hash(b"")},
            )
            verify_staged_tree(compile_dir, {"Candidate.lean", "Candidate.olean", "manifest.json"})

            compile_run = self._backend.execute(
                self._execution_request(
                    entrypoint=_COMPILE_ENTRYPOINT,
                    args=(_SOURCE_IN_CONTAINER, _ARTIFACT_IN_CONTAINER),
                    staging_root=compile_dir,
                    approved_names=frozenset(
                        {"Candidate.lean", "Candidate.olean", "manifest.json"}
                    ),
                    input_file=source_path,
                    input_container_path=_SOURCE_IN_CONTAINER,
                    output_file=artifact_path,
                    output_container_path=_ARTIFACT_IN_CONTAINER,
                    timeout_s=request.timeout_s,
                    memory_cap_gb=request.memory_cap_gb,
                    output_cap_bytes=policy.output_cap_bytes,
                )
            )

            exit_code = compile_run.exit_code
            diagnostic_target, unsolved_goals, diagnostic_axioms = parse_lean_output(
                compile_run.stdout,
                compile_run.stderr,
                declaration_name=target,
                exit_code=exit_code,
            )
            del diagnostic_target
            if (
                exit_code != 0
                or compile_run.timed_out
                or compile_run.cancelled
                or compile_run.output_truncated
                or target is None
            ):
                status = (
                    ProofAuditStatus.TRUNCATED
                    if compile_run.output_truncated
                    else ProofAuditStatus.INCOMPLETE
                )
                return self._make_result(
                    compile_run=compile_run,
                    source_hash=source_hash,
                    compiler_attempt_id=compiler_attempt_id,
                    unsolved_goals=unsolved_goals,
                    diagnostic_axioms=diagnostic_axioms,
                    target_declaration_exists=False,
                    compiled_artifact_hash=None,
                    audit_attempt_id=None,
                    proof_audit=ProofAuditResult(
                        status=status,
                        detail="compilation did not produce an auditable confined artifact",
                    ),
                )

            artifact = artifact_path.read_bytes()
            if not artifact or len(artifact) > policy.scratch_mb * 1024 * 1024:
                return self._make_result(
                    compile_run=compile_run,
                    source_hash=source_hash,
                    compiler_attempt_id=compiler_attempt_id,
                    unsolved_goals=unsolved_goals,
                    diagnostic_axioms=diagnostic_axioms,
                    target_declaration_exists=False,
                    compiled_artifact_hash=None,
                    audit_attempt_id=None,
                    proof_audit=ProofAuditResult(
                        status=ProofAuditStatus.MALFORMED,
                        detail="compiler artifact is absent or exceeds the scratch ceiling",
                    ),
                )
            artifact_hash = content_hash(artifact)

            used_output = len(compile_run.stdout.encode()) + len(compile_run.stderr.encode())
            remaining_output = policy.output_cap_bytes - used_output
            if remaining_output <= 0:
                return self._make_result(
                    compile_run=compile_run,
                    source_hash=source_hash,
                    compiler_attempt_id=compiler_attempt_id,
                    unsolved_goals=unsolved_goals,
                    diagnostic_axioms=diagnostic_axioms,
                    target_declaration_exists=False,
                    compiled_artifact_hash=artifact_hash,
                    audit_attempt_id=None,
                    proof_audit=ProofAuditResult(
                        status=ProofAuditStatus.TRUNCATED,
                        detail="compile output exhausted the combined output budget",
                    ),
                )

            return self._audit_artifact(
                request=request,
                target=target,
                artifact=artifact,
                artifact_hash=artifact_hash,
                source_hash=source_hash,
                compiler_attempt_id=compiler_attempt_id,
                compile_run=compile_run,
                diagnostic_axioms=diagnostic_axioms,
                unsolved_goals=unsolved_goals,
                remaining_output=remaining_output,
                remaining_timeout_s=attempt_deadline - time.monotonic(),
            )

    def _audit_artifact(
        self,
        *,
        request: CompileRequest,
        target: str,
        artifact: bytes,
        artifact_hash: str,
        source_hash: str,
        compiler_attempt_id: str,
        compile_run: ConfinedExecutionResult,
        diagnostic_axioms: list[str],
        unsolved_goals: int,
        remaining_output: int,
        remaining_timeout_s: float,
    ) -> CompileResult:
        audit_attempt_id = uuid.uuid4().hex
        if remaining_timeout_s <= 0:
            exhausted = ConfinedExecutionResult(
                exit_code=-9,
                timed_out=True,
                cancelled=False,
                output_truncated=False,
                stdout="",
                stderr="",
                duration_ms=0,
            )
            return self._make_result(
                compile_run=compile_run,
                source_hash=source_hash,
                compiler_attempt_id=compiler_attempt_id,
                unsolved_goals=unsolved_goals,
                diagnostic_axioms=diagnostic_axioms,
                target_declaration_exists=False,
                compiled_artifact_hash=artifact_hash,
                audit_attempt_id=None,
                proof_audit=ProofAuditResult(
                    status=ProofAuditStatus.INCOMPLETE,
                    detail="compile exhausted the combined compile/audit wall-time budget",
                ),
                audit_run=exhausted,
            )
        with _private_stage() as audit_dir_raw:
            audit_dir = Path(audit_dir_raw)
            artifact_path = audit_dir / "Candidate.olean"
            artifact_path.write_bytes(artifact)
            artifact_path.chmod(0o444)
            _write_manifest(audit_dir, {"Candidate.olean": artifact_hash})
            verify_staged_tree(audit_dir, {"Candidate.olean", "manifest.json"})

            audit_run = self._backend.execute(
                self._execution_request(
                    entrypoint=_AUDIT_ENTRYPOINT,
                    args=(_AUDIT_ARTIFACT_IN_CONTAINER, target),
                    staging_root=audit_dir,
                    approved_names=frozenset({"Candidate.olean", "manifest.json"}),
                    input_file=artifact_path,
                    input_container_path=_AUDIT_ARTIFACT_IN_CONTAINER,
                    output_file=None,
                    output_container_path=None,
                    timeout_s=remaining_timeout_s,
                    memory_cap_gb=request.memory_cap_gb,
                    output_cap_bytes=remaining_output,
                )
            )

        stderr = compile_run.stderr
        if audit_run.stderr:
            stderr = f"{stderr}\n[audit diagnostics]\n{audit_run.stderr}".strip()
        duration_ms = compile_run.duration_ms + audit_run.duration_ms
        if audit_run.output_truncated:
            return self._make_result(
                compile_run=compile_run,
                source_hash=source_hash,
                compiler_attempt_id=compiler_attempt_id,
                unsolved_goals=unsolved_goals,
                diagnostic_axioms=diagnostic_axioms,
                target_declaration_exists=False,
                compiled_artifact_hash=artifact_hash,
                audit_attempt_id=audit_attempt_id,
                proof_audit=ProofAuditResult(
                    status=ProofAuditStatus.TRUNCATED, detail="trusted audit output was truncated"
                ),
                audit_run=audit_run,
                stderr=stderr,
                duration_ms=duration_ms,
            )
        if audit_run.exit_code != 0 or audit_run.timed_out or audit_run.cancelled:
            return self._make_result(
                compile_run=compile_run,
                source_hash=source_hash,
                compiler_attempt_id=compiler_attempt_id,
                unsolved_goals=unsolved_goals,
                diagnostic_axioms=diagnostic_axioms,
                target_declaration_exists=False,
                compiled_artifact_hash=artifact_hash,
                audit_attempt_id=audit_attempt_id,
                proof_audit=ProofAuditResult(
                    status=ProofAuditStatus.INCOMPLETE,
                    detail="trusted audit process did not finish",
                ),
                audit_run=audit_run,
                stderr=stderr,
                duration_ms=duration_ms,
            )
        try:
            decoded = json.loads(audit_run.stdout, object_pairs_hook=_reject_duplicate_json_keys)
            payload = _AuditPayload.model_validate(decoded)
        except (ValueError, ValidationError, TypeError) as exc:
            return self._make_result(
                compile_run=compile_run,
                source_hash=source_hash,
                compiler_attempt_id=compiler_attempt_id,
                unsolved_goals=unsolved_goals,
                diagnostic_axioms=diagnostic_axioms,
                target_declaration_exists=False,
                compiled_artifact_hash=artifact_hash,
                audit_attempt_id=audit_attempt_id,
                proof_audit=ProofAuditResult(
                    status=ProofAuditStatus.MALFORMED,
                    detail=f"trusted audit payload is malformed: {exc}",
                ),
                audit_run=audit_run,
                stderr=stderr,
                duration_ms=duration_ms,
            )
        if payload.target_declaration != target:
            return self._make_result(
                compile_run=compile_run,
                source_hash=source_hash,
                compiler_attempt_id=compiler_attempt_id,
                unsolved_goals=unsolved_goals,
                diagnostic_axioms=diagnostic_axioms,
                target_declaration_exists=False,
                compiled_artifact_hash=artifact_hash,
                audit_attempt_id=audit_attempt_id,
                proof_audit=ProofAuditResult(
                    status=ProofAuditStatus.CONFLICTING,
                    detail="trusted audit target conflicts with the requested declaration",
                ),
                audit_run=audit_run,
                stderr=stderr,
                duration_ms=duration_ms,
            )

        envelope = ProofAuditEnvelope(
            audit_attempt_id=audit_attempt_id,
            compiler_attempt_id=compiler_attempt_id,
            target_declaration=target,
            submitted_source_hash=source_hash,
            compiled_source_hash=source_hash,
            compiled_artifact_hash=artifact_hash,
            toolchain_id=self.toolchain_id,
            transitive_axioms=payload.transitive_axioms,
        )
        return self._make_result(
            compile_run=compile_run,
            source_hash=source_hash,
            compiler_attempt_id=compiler_attempt_id,
            unsolved_goals=unsolved_goals,
            diagnostic_axioms=diagnostic_axioms,
            target_declaration_exists=True,
            compiled_artifact_hash=artifact_hash,
            audit_attempt_id=audit_attempt_id,
            proof_audit=ProofAuditResult(
                status=ProofAuditStatus.COMPLETE,
                envelopes=[envelope.model_dump(mode="json")],
            ),
            audit_run=audit_run,
            stderr=stderr,
            duration_ms=duration_ms,
        )

    @staticmethod
    def _make_result(
        *,
        compile_run: ConfinedExecutionResult,
        source_hash: str,
        compiler_attempt_id: str,
        unsolved_goals: int,
        diagnostic_axioms: list[str],
        target_declaration_exists: bool,
        compiled_artifact_hash: str | None,
        audit_attempt_id: str | None,
        proof_audit: ProofAuditResult,
        audit_run: ConfinedExecutionResult | None = None,
        stderr: str | None = None,
        duration_ms: int | None = None,
    ) -> CompileResult:
        return CompileResult(
            exit_code=compile_run.exit_code,
            timed_out=compile_run.timed_out or bool(audit_run and audit_run.timed_out),
            target_declaration_exists=target_declaration_exists,
            unsolved_goals=unsolved_goals,
            transitive_axioms=diagnostic_axioms,
            compiled_source_hash=source_hash,
            compiler_attempt_id=compiler_attempt_id,
            audit_attempt_id=audit_attempt_id,
            compiled_artifact_hash=compiled_artifact_hash,
            proof_audit=proof_audit,
            stdout=compile_run.stdout,
            stderr=compile_run.stderr if stderr is None else stderr,
            duration_ms=compile_run.duration_ms if duration_ms is None else duration_ms,
        )

    def _execution_request(
        self,
        *,
        entrypoint: str,
        args: tuple[str, ...],
        staging_root: Path,
        approved_names: frozenset[str],
        input_file: Path,
        input_container_path: str,
        output_file: Path | None,
        output_container_path: str | None,
        timeout_s: float,
        memory_cap_gb: int,
        output_cap_bytes: int,
    ) -> ConfinedExecutionRequest:
        policy = self._settings.policy
        return ConfinedExecutionRequest(
            image=self._settings.image,
            entrypoint=entrypoint,
            args=args,
            staging_root=staging_root,
            approved_names=approved_names,
            input_file=input_file,
            input_container_path=input_container_path,
            output_file=output_file,
            output_container_path=output_container_path,
            timeout_s=timeout_s,
            memory_cap_gb=memory_cap_gb,
            pids_limit=policy.pids_limit,
            output_cap_bytes=output_cap_bytes,
            scratch_mb=policy.scratch_mb,
            nofile_limit=policy.nofile_limit,
            cpus=policy.cpus,
            cancel_event=self._cancel_event,
        )


class DockerOciExecutionBackend:
    """Docker-compatible CLI backend. It never pulls, shells out, or runs a host fallback."""

    def __init__(self, runtime: str = "docker") -> None:
        if runtime != "docker":
            raise ValueError("only the Docker-compatible 'docker' runtime is supported")
        self._runtime = runtime

    def execute(self, request: ConfinedExecutionRequest) -> ConfinedExecutionResult:
        try:
            ConfinedExecutionPolicy(
                timeout_s=request.timeout_s,
                memory_cap_gb=request.memory_cap_gb,
                pids_limit=request.pids_limit,
                output_cap_bytes=request.output_cap_bytes,
                scratch_mb=request.scratch_mb,
                nofile_limit=request.nofile_limit,
                cpus=request.cpus,
            )
        except ValidationError as exc:
            raise LeanToolchainError(f"OCI request exceeds a confinement ceiling: {exc}") from exc
        deadline = time.monotonic() + request.timeout_s
        runtime = shutil.which(self._runtime)
        if runtime is None:
            raise LeanToolchainError(
                "Docker-compatible OCI runtime is unavailable; refusing host execution"
            )
        validate_digest_pinned_image(request.image)
        verify_staged_tree(request.staging_root, set(request.approved_names))
        self._verify_mount(request.staging_root, request.input_file)
        if request.output_file is not None:
            self._verify_mount(request.staging_root, request.output_file)
        self._assert_image_local(
            runtime,
            request.image,
            timeout_s=self._remaining_timeout(deadline, maximum=15),
        )

        container_name = f"paper-rag-lean-{uuid.uuid4().hex}"
        create = self._run_small(
            self._create_argv(runtime, container_name, request),
            timeout_s=self._remaining_timeout(deadline, maximum=15),
        )
        if create.returncode != 0:
            raise LeanToolchainError(f"OCI container creation failed: {create.stderr.strip()}")
        container_id = create.stdout.strip()
        if not container_id:
            raise LeanToolchainError("OCI runtime returned no container identity")

        start = time.perf_counter()
        timed_out = False
        cancelled = False
        exceeded = threading.Event()
        total = 0
        lock = threading.Lock()
        stdout_buf = bytearray()
        stderr_buf = bytearray()
        proc: subprocess.Popen[bytes] | None = None

        def drain(stream, target: bytearray) -> None:  # type: ignore[no-untyped-def]
            nonlocal total
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    return
                with lock:
                    remaining = max(0, request.output_cap_bytes - total)
                    target.extend(chunk[:remaining])
                    total += len(chunk)
                    if total > request.output_cap_bytes:
                        exceeded.set()

        try:
            try:
                proc = subprocess.Popen(
                    [runtime, "start", "--attach", container_id],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=self._cli_env(runtime),
                )
            except OSError as exc:
                raise LeanToolchainError(
                    f"OCI runtime could not attach to the confined container: {exc}"
                ) from exc
            assert proc.stdout is not None and proc.stderr is not None
            readers = [
                threading.Thread(target=drain, args=(proc.stdout, stdout_buf), daemon=True),
                threading.Thread(target=drain, args=(proc.stderr, stderr_buf), daemon=True),
            ]
            for reader in readers:
                reader.start()
            while proc.poll() is None:
                if request.cancel_event.is_set():
                    cancelled = True
                    self._kill(runtime, container_id)
                    break
                if exceeded.is_set():
                    self._kill(runtime, container_id)
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    self._kill(runtime, container_id)
                    break
                time.sleep(0.02)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            for reader in readers:
                reader.join(timeout=5)
            inspected_exit = self._container_exit_code(runtime, container_id)
        finally:
            self._remove(runtime, container_id)

        duration_ms = int((time.perf_counter() - start) * 1000)
        return ConfinedExecutionResult(
            exit_code=(-9 if timed_out or cancelled or exceeded.is_set() else inspected_exit),
            timed_out=timed_out,
            cancelled=cancelled,
            output_truncated=exceeded.is_set(),
            stdout=bytes(stdout_buf).decode("utf-8", errors="replace"),
            stderr=bytes(stderr_buf).decode("utf-8", errors="replace"),
            duration_ms=duration_ms,
        )

    def _create_argv(
        self, runtime: str, container_name: str, request: ConfinedExecutionRequest
    ) -> list[str]:
        memory = f"{request.memory_cap_gb}g"
        argv = [
            runtime,
            "create",
            "--pull=never",
            "--name",
            container_name,
            "--label",
            "paper-rag.confined-lean=true",
            "--network=none",
            "--read-only",
            "--user",
            "65532:65532",
            "--cap-drop=ALL",
            "--security-opt",
            "no-new-privileges=true",
            "--pids-limit",
            str(request.pids_limit),
            "--memory",
            memory,
            "--memory-swap",
            memory,
            "--cpus",
            str(request.cpus),
            "--ulimit",
            f"nofile={request.nofile_limit}:{request.nofile_limit}",
            "--ulimit",
            f"fsize={request.scratch_mb * 1024 * 1024}:{request.scratch_mb * 1024 * 1024}",
            "--tmpfs",
            f"/work:rw,noexec,nosuid,nodev,size={request.scratch_mb}m,uid=65532,gid=65532",
            "--tmpfs",
            "/home/sandbox:rw,noexec,nosuid,nodev,size=1m,uid=65532,gid=65532",
            "--env",
            "HOME=/home/sandbox",
            "--log-driver=none",
            "--mount",
            self._mount_arg(request.input_file, request.input_container_path, read_only=True),
        ]
        if request.output_file is not None and request.output_container_path is not None:
            argv.extend(
                [
                    "--mount",
                    self._mount_arg(
                        request.output_file, request.output_container_path, read_only=False
                    ),
                ]
            )
        argv.extend(["--entrypoint", request.entrypoint, request.image, *request.args])
        return argv

    @staticmethod
    def _mount_arg(path: Path, target: str, *, read_only: bool) -> str:
        value = f"type=bind,src={path},dst={target},bind-propagation=rprivate"
        return f"{value},readonly" if read_only else value

    @staticmethod
    def _verify_mount(root: Path, path: Path) -> None:
        root = root.resolve(strict=True)
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
            raise LeanToolchainError(f"OCI mount is not a regular no-follow file: {path}")
        if not path.resolve(strict=True).is_relative_to(root):
            raise LeanToolchainError(f"OCI mount escapes its private staging root: {path}")

    def _assert_image_local(self, runtime: str, image: str, *, timeout_s: float) -> None:
        inspected = self._run_small([runtime, "image", "inspect", image], timeout_s=timeout_s)
        if inspected.returncode != 0:
            raise LeanToolchainError(
                f"digest-pinned OCI image is not present locally; refusing implicit pull: {image}"
            )

    def _container_exit_code(self, runtime: str, container_id: str) -> int:
        result = self._run_small(
            [runtime, "inspect", "--format", "{{.State.ExitCode}}", container_id], timeout_s=5
        )
        try:
            return int(result.stdout.strip())
        except ValueError:
            return -1

    def _kill(self, runtime: str, container_id: str) -> None:
        self._run_small([runtime, "kill", "--signal", "KILL", container_id], timeout_s=5)

    def _remove(self, runtime: str, container_id: str) -> None:
        result = self._run_small([runtime, "rm", "--force", "--volumes", container_id], timeout_s=5)
        if result.returncode != 0:
            raise LeanToolchainError(
                f"OCI cleanup failed; container {container_id} may still exist: "
                f"{result.stderr.strip()}"
            )

    @staticmethod
    def _remaining_timeout(deadline: float, *, maximum: float) -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise LeanToolchainError("confined execution wall-time budget was exhausted")
        return min(remaining, maximum)

    def _run_small(self, argv: list[str], *, timeout_s: float) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                env=self._cli_env(argv[0]),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise LeanToolchainError(f"OCI runtime command failed closed: {exc}") from exc

    @staticmethod
    def _cli_env(runtime: str) -> dict[str, str]:
        """Use only the local default socket and a fixed executable search path."""

        runtime_dir = str(Path(runtime).parent)
        return {
            "PATH": os.pathsep.join((runtime_dir, "/usr/bin", "/bin")),
            "HOME": "/nonexistent",
            "DOCKER_CONFIG": "/nonexistent/paper-rag-docker-config",
            "DOCKER_HOST": "unix:///var/run/docker.sock",
        }
