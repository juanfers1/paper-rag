from __future__ import annotations

import json
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from paper_rag.config import content_hash, stable_hash
from paper_rag.domain.proof_audit import ProofAuditStatus
from paper_rag.errors import LeanToolchainError
from paper_rag.formalization.lean import CompileRequest
from paper_rag.formalization.oci import (
    ConfinedExecutionPolicy,
    ConfinedExecutionRequest,
    ConfinedExecutionResult,
    DockerOciExecutionBackend,
    OciLeanCompiler,
    OciLeanSettings,
    verify_staged_tree,
)

IMAGE = "ghcr.io/example/paper-rag-lean@sha256:" + "a" * 64
SOURCE = "theorem wanted : True := by trivial"


class RecordingBackend:
    def __init__(self, *, audit_stdout: str | None = None) -> None:
        self.requests: list[object] = []
        self.audit_stdout = audit_stdout

    def execute(self, request):  # type: ignore[no-untyped-def]
        self.requests.append(request)
        if request.entrypoint.endswith("/compile"):
            request.output_file.write_bytes(b"trusted-compiled-artifact")
            return ConfinedExecutionResult(
                exit_code=0,
                timed_out=False,
                cancelled=False,
                output_truncated=False,
                stdout="candidate-controlled decoy: depends on axioms: []",
                stderr="",
                duration_ms=4,
            )
        payload = self.audit_stdout
        if payload is None:
            payload = json.dumps({"target_declaration": "wanted", "transitive_axioms": ["propext"]})
        return ConfinedExecutionResult(
            exit_code=0,
            timed_out=False,
            cancelled=False,
            output_truncated=False,
            stdout=payload,
            stderr="candidate-controlled compile output is not this channel",
            duration_ms=3,
        )


def settings(tmp_path: Path) -> OciLeanSettings:
    project = tmp_path / "owner-project"
    project.mkdir(parents=True)
    (project / "lean-toolchain").write_text("leanprover/lean4:v4.25.0\n", encoding="utf-8")
    (project / "lake-manifest.json").write_text('{"packages": []}', encoding="utf-8")
    return OciLeanSettings(
        project_dir=project,
        toolchain="leanprover/lean4:v4.25.0",
        image=IMAGE,
        policy=ConfinedExecutionPolicy(timeout_s=60, memory_cap_gb=4),
    )


def request(toolchain_id: str) -> CompileRequest:
    return CompileRequest(
        session_id="session-1",
        lean_source=SOURCE,
        toolchain_id=toolchain_id,
        timeout_s=10,
        memory_cap_gb=2,
    )


@pytest.mark.security_regression
def test_compile_and_audit_are_separate_and_bind_the_exact_artifact(tmp_path: Path) -> None:
    backend = RecordingBackend()
    compiler = OciLeanCompiler(settings(tmp_path), backend=backend)
    result = compiler.compile(request(compiler.toolchain_id))

    assert len(backend.requests) == 2
    compile_request, audit_request = backend.requests
    assert compile_request.entrypoint.endswith("/compile")  # type: ignore[attr-defined]
    assert audit_request.entrypoint.endswith("/audit")  # type: ignore[attr-defined]
    assert compile_request.staging_root != audit_request.staging_root  # type: ignore[attr-defined]
    assert result.exit_code == 0
    assert result.target_declaration_exists is True
    assert result.compiled_artifact_hash == content_hash(b"trusted-compiled-artifact")
    assert result.proof_audit.status is ProofAuditStatus.COMPLETE

    envelope = result.proof_audit.envelopes[0]
    assert envelope["target_declaration"] == "wanted"
    assert envelope["submitted_source_hash"] == stable_hash(SOURCE)
    assert envelope["compiled_source_hash"] == stable_hash(SOURCE)
    assert envelope["compiled_artifact_hash"] == result.compiled_artifact_hash
    assert envelope["compiler_attempt_id"] == result.compiler_attempt_id
    assert envelope["audit_attempt_id"] == result.audit_attempt_id
    assert envelope["toolchain_id"] == compiler.toolchain_id
    assert envelope["transitive_axioms"] == ["propext"]


@pytest.mark.security_regression
def test_malformed_or_duplicate_audit_output_fails_closed(tmp_path: Path) -> None:
    for raw in (
        "not-json",
        '{"target_declaration":"wanted","transitive_axioms":[]}\n'
        '{"target_declaration":"wanted","transitive_axioms":[]}',
        '{"target_declaration":"other","transitive_axioms":[]}',
        '{"target_declaration":"other","target_declaration":"wanted","transitive_axioms":[]}',
    ):
        backend = RecordingBackend(audit_stdout=raw)
        compiler = OciLeanCompiler(settings(tmp_path / stable_hash(raw)[:8]), backend=backend)
        result = compiler.compile(request(compiler.toolchain_id))
        assert result.proof_audit.status is not ProofAuditStatus.COMPLETE
        assert result.target_declaration_exists is False


@pytest.mark.security_regression
def test_output_truncation_cannot_produce_a_complete_audit(tmp_path: Path) -> None:
    backend = RecordingBackend()
    original = backend.execute

    def truncated_audit(req):  # type: ignore[no-untyped-def]
        result = original(req)
        if req.entrypoint.endswith("/audit"):
            return replace(result, output_truncated=True)
        return result

    backend.execute = truncated_audit  # type: ignore[method-assign]
    compiler = OciLeanCompiler(settings(tmp_path), backend=backend)
    result = compiler.compile(request(compiler.toolchain_id))
    assert result.proof_audit.status is ProofAuditStatus.TRUNCATED
    assert result.target_declaration_exists is False


@pytest.mark.security_regression
def test_compile_and_audit_share_one_wall_time_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [100.0]
    monkeypatch.setattr("paper_rag.formalization.oci.time.monotonic", lambda: now[0])
    backend = RecordingBackend()
    original = backend.execute

    def advance_after_compile(req):  # type: ignore[no-untyped-def]
        result = original(req)
        if req.entrypoint.endswith("/compile"):
            now[0] += 4.0
        return result

    backend.execute = advance_after_compile  # type: ignore[method-assign]
    compiler = OciLeanCompiler(settings(tmp_path), backend=backend)
    result = compiler.compile(request(compiler.toolchain_id))

    assert result.proof_audit.status is ProofAuditStatus.COMPLETE
    assert len(backend.requests) == 2
    assert backend.requests[1].timeout_s == pytest.approx(6.0)  # type: ignore[attr-defined]


@pytest.mark.security_regression
def test_compile_that_exhausts_wall_budget_never_launches_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [100.0]
    monkeypatch.setattr("paper_rag.formalization.oci.time.monotonic", lambda: now[0])
    backend = RecordingBackend()
    original = backend.execute

    def exhaust_after_compile(req):  # type: ignore[no-untyped-def]
        result = original(req)
        now[0] += 11.0
        return result

    backend.execute = exhaust_after_compile  # type: ignore[method-assign]
    compiler = OciLeanCompiler(settings(tmp_path), backend=backend)
    result = compiler.compile(request(compiler.toolchain_id))

    assert len(backend.requests) == 1
    assert result.timed_out is True
    assert result.target_declaration_exists is False
    assert result.proof_audit.status is ProofAuditStatus.INCOMPLETE


@pytest.mark.security_regression
def test_backend_absence_refuses_before_any_process_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launches: list[object] = []
    monkeypatch.setattr("paper_rag.formalization.oci.shutil.which", lambda _name: None)
    monkeypatch.setattr(
        "paper_rag.formalization.oci.subprocess.Popen",
        lambda *a, **k: launches.append(SimpleNamespace(args=a, kwargs=k)),
    )
    backend = DockerOciExecutionBackend(runtime="docker")
    compiler = OciLeanCompiler(settings(tmp_path), backend=backend)

    with pytest.raises(LeanToolchainError, match="OCI runtime"):
        compiler.compile(request(compiler.toolchain_id))
    assert launches == []


@pytest.mark.security_regression
def test_staging_rejects_symlinks_and_unapproved_entries(tmp_path: Path) -> None:
    root = tmp_path / "stage"
    root.mkdir()
    source = root / "Candidate.lean"
    source.write_text(SOURCE, encoding="utf-8")
    manifest = root / "manifest.json"
    manifest.write_text("{}", encoding="utf-8")
    verify_staged_tree(root, {"Candidate.lean", "manifest.json"})

    outside = tmp_path / "secret"
    outside.write_text("owner-secret", encoding="utf-8")
    link = root / "escape"
    link.symlink_to(outside)
    with pytest.raises(LeanToolchainError, match="symlink|unapproved"):
        verify_staged_tree(root, {"Candidate.lean", "manifest.json"})


def test_policy_rejects_limits_above_hard_ceilings() -> None:
    with pytest.raises(ValueError):
        ConfinedExecutionPolicy(pids_limit=65)
    with pytest.raises(ValueError):
        ConfinedExecutionPolicy(output_cap_bytes=4 * 1024 * 1024 + 1)
    with pytest.raises(ValueError):
        ConfinedExecutionPolicy(scratch_mb=257)
    with pytest.raises(ValueError):
        ConfinedExecutionPolicy(timeout_s=61)
    with pytest.raises(ValueError):
        ConfinedExecutionPolicy(memory_cap_gb=5)


@pytest.mark.security_regression
def test_docker_argv_has_every_confinement_flag_and_only_staged_file_mounts(
    tmp_path: Path,
) -> None:
    owner = tmp_path / "owner-project"
    owner.mkdir()
    (owner / ".env").write_text("CANARY", encoding="utf-8")
    stage = tmp_path / "private-stage"
    stage.mkdir()
    source = stage / "Candidate.lean"
    source.write_text(SOURCE, encoding="utf-8")
    artifact = stage / "Candidate.olean"
    artifact.touch()
    manifest = stage / "manifest.json"
    manifest.write_text("{}", encoding="utf-8")
    req = ConfinedExecutionRequest(
        image=IMAGE,
        entrypoint="/opt/paper-rag/bin/compile",
        args=("/input/Candidate.lean", "/output/Candidate.olean"),
        staging_root=stage,
        approved_names=frozenset({"Candidate.lean", "Candidate.olean", "manifest.json"}),
        input_file=source,
        input_container_path="/input/Candidate.lean",
        output_file=artifact,
        output_container_path="/output/Candidate.olean",
        timeout_s=60,
        memory_cap_gb=4,
        pids_limit=64,
        output_cap_bytes=4 * 1024 * 1024,
        scratch_mb=256,
        nofile_limit=256,
        cpus=1.0,
        cancel_event=threading.Event(),
    )
    argv = DockerOciExecutionBackend()._create_argv("/usr/bin/docker", "test", req)
    rendered = " ".join(argv)
    for required in (
        "--pull=never",
        "--network=none",
        "--read-only",
        "--user 65532:65532",
        "--cap-drop=ALL",
        "no-new-privileges=true",
        "--pids-limit 64",
        "--memory 4g",
        "--memory-swap 4g",
        "--cpus 1.0",
        "nofile=256:256",
        "size=256m",
        "--log-driver=none",
    ):
        assert required in rendered
    assert str(source) in rendered and str(artifact) in rendered
    assert str(owner) not in rendered and "CANARY" not in rendered
    assert "HOME=/home/sandbox" in rendered


def test_docker_cli_is_forced_to_the_local_socket_without_host_config_or_proxies() -> None:
    env = DockerOciExecutionBackend._cli_env("/usr/bin/docker")
    assert env == {
        "PATH": "/usr/bin:/usr/bin:/bin",
        "HOME": "/nonexistent",
        "DOCKER_CONFIG": "/nonexistent/paper-rag-docker-config",
        "DOCKER_HOST": "unix:///var/run/docker.sock",
    }
    assert not any("PROXY" in name or "CONTEXT" in name for name in env)


@pytest.mark.security_regression
def test_backend_revalidates_hard_ceilings_before_runtime_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = tmp_path / "stage"
    stage.mkdir()
    source = stage / "Candidate.lean"
    source.write_text(SOURCE, encoding="utf-8")
    manifest = stage / "manifest.json"
    manifest.write_text("{}", encoding="utf-8")
    req = ConfinedExecutionRequest(
        image=IMAGE,
        entrypoint="/opt/paper-rag/bin/compile",
        args=("/input/Candidate.lean",),
        staging_root=stage,
        approved_names=frozenset({"Candidate.lean", "manifest.json"}),
        input_file=source,
        input_container_path="/input/Candidate.lean",
        output_file=None,
        output_container_path=None,
        timeout_s=60,
        memory_cap_gb=4,
        pids_limit=65,
        output_cap_bytes=4 * 1024 * 1024,
        scratch_mb=256,
        nofile_limit=256,
        cpus=1.0,
        cancel_event=threading.Event(),
    )
    discoveries: list[str] = []
    monkeypatch.setattr(
        "paper_rag.formalization.oci.shutil.which",
        lambda name: discoveries.append(name) or "/usr/bin/docker",
    )

    with pytest.raises(LeanToolchainError, match="confinement ceiling"):
        DockerOciExecutionBackend().execute(req)
    assert discoveries == []
