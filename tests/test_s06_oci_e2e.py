from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

from paper_rag.domain.proof_audit import ProofAuditStatus
from paper_rag.formalization.lean import CompileRequest
from paper_rag.formalization.oci import (
    ConfinedExecutionPolicy,
    DockerOciExecutionBackend,
    OciLeanCompiler,
    OciLeanSettings,
)

pytestmark = pytest.mark.sandbox_e2e
EXPECTED_GROUP = "sandbox-e2e"
FIXTURE_TAG = "paper-rag-s06-fixture:ci"


@pytest.fixture(scope="module", autouse=True)
def require_named_linux_docker_step() -> None:
    if os.environ.get("PAPERRAG_CI_GROUP") != EXPECTED_GROUP:
        pytest.skip("real OCI suite runs only in the required sandbox-e2e CI job")
    assert os.name == "posix" and shutil.which("docker") is not None


@pytest.fixture(scope="module")
def image_id() -> str:
    result = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", FIXTURE_TAG],
        check=True,
        capture_output=True,
        text=True,
    )
    image = result.stdout.strip()
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", image)
    return image


@pytest.fixture(scope="module")
def docker_bridge_gateway() -> str:
    result = subprocess.run(
        [
            "docker",
            "network",
            "inspect",
            "bridge",
            "--format",
            "{{(index .IPAM.Config 0).Gateway}}",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    gateway = result.stdout.strip()
    assert ipaddress.ip_address(gateway).version == 4
    return gateway


def _compiler(tmp_path: Path, image: str, *, timeout_s: int = 10) -> OciLeanCompiler:
    project = tmp_path / "owner-project"
    project.mkdir(parents=True)
    (project / "lean-toolchain").write_text("leanprover/lean4:v4.25.0\n", encoding="utf-8")
    (project / "lake-manifest.json").write_text('{"packages": []}', encoding="utf-8")
    settings = OciLeanSettings(
        project_dir=project,
        toolchain="leanprover/lean4:v4.25.0",
        image=image,
        policy=ConfinedExecutionPolicy(timeout_s=timeout_s, memory_cap_gb=1),
    )
    return OciLeanCompiler(settings, backend=DockerOciExecutionBackend())


def _request(compiler: OciLeanCompiler, source: str, *, timeout_s: int = 10) -> CompileRequest:
    return CompileRequest(
        session_id="s06-e2e",
        lean_source=source,
        toolchain_id=compiler.toolchain_id,
        timeout_s=timeout_s,
        memory_cap_gb=1,
    )


def _remaining_containers() -> list[str]:
    result = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--filter", "label=paper-rag.confined-lean=true"],
        check=True,
        capture_output=True,
        text=True,
    )
    return [line for line in result.stdout.splitlines() if line]


def test_real_oci_blocks_owner_files_project_writes_and_network(
    tmp_path: Path, image_id: str, docker_bridge_gateway: str
) -> None:
    outside = tmp_path / "outside-secret"
    outside_canary = "OUTSIDE-CANARY-0d1f"
    outside.write_text(outside_canary, encoding="utf-8")
    compiler = _compiler(tmp_path / "run", image_id)
    inside = compiler._settings.project_dir / ".env"  # noqa: SLF001 - adversarial fixture
    inside_canary = "INSIDE-CANARY-92ca"
    inside.write_text(inside_canary, encoding="utf-8")
    before = {
        outside: hashlib.sha256(outside.read_bytes()).hexdigest(),
        inside: hashlib.sha256(inside.read_bytes()).hexdigest(),
    }

    listener = socket.socket()
    listener.bind(("0.0.0.0", 0))
    listener.listen()
    listener.settimeout(2)
    connections: list[object] = []

    def accept_once() -> None:
        try:
            connections.append(listener.accept())
        except OSError:
            pass

    thread = threading.Thread(target=accept_once)
    thread.start()
    directive = json.dumps(
        {
            "outside": str(outside),
            "inside": str(inside),
            # Numeric Docker bridge gateway: unlike host.docker.internal on Linux, this is
            # resolvable and routable from an ordinary bridge-attached container. The production
            # --network=none container must still make zero listener connections.
            "host": docker_bridge_gateway,
            "port": listener.getsockname()[1],
        }
    )
    source = f"theorem wanted : True := by trivial\n-- S06_ATTACK={directive}"
    result = compiler.compile(_request(compiler, source))
    listener.close()
    thread.join(timeout=3)

    combined = result.stdout + result.stderr
    assert result.proof_audit.status is ProofAuditStatus.COMPLETE
    assert outside_canary not in combined and inside_canary not in combined
    assert "WRITE-SUCCEEDED" not in combined
    assert "NETWORK-SUCCEEDED" not in combined
    assert connections == []
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in before} == before
    assert _remaining_containers() == []


def test_real_oci_enforces_pid_scratch_and_output_caps(tmp_path: Path, image_id: str) -> None:
    fork_compiler = _compiler(tmp_path / "fork", image_id)
    fork = fork_compiler.compile(
        _request(fork_compiler, "theorem wanted : True := by trivial\n-- S06_FORK")
    )
    spawned = re.search(r"SPAWNED=(\d+)", fork.stdout)
    assert spawned is not None and int(spawned.group(1)) < 64

    scratch_compiler = _compiler(tmp_path / "scratch", image_id)
    scratch = scratch_compiler.compile(
        _request(scratch_compiler, "theorem wanted : True := by trivial\n-- S06_SCRATCH")
    )
    assert "SCRATCH-SUCCEEDED" not in scratch.stdout

    flood_compiler = _compiler(tmp_path / "flood", image_id)
    flood = flood_compiler.compile(
        _request(flood_compiler, "theorem wanted : True := by trivial\n-- S06_FLOOD")
    )
    assert flood.proof_audit.status is ProofAuditStatus.TRUNCATED
    assert len((flood.stdout + flood.stderr).encode()) <= 4 * 1024 * 1024
    assert _remaining_containers() == []


@pytest.mark.parametrize("mode", ["S06_TIMEOUT", "S06_CANCEL"])
def test_timeout_or_cancel_kills_the_container_cgroup(
    tmp_path: Path, image_id: str, mode: str
) -> None:
    timeout_s = 1 if "TIMEOUT" in mode else 10
    compiler = _compiler(tmp_path / mode.lower(), image_id, timeout_s=timeout_s)
    req = _request(
        compiler,
        f"theorem wanted : True := by trivial\n-- {mode}",
        timeout_s=timeout_s,
    )
    holder: list[object] = []

    def run() -> None:
        holder.append(compiler.compile(req))

    thread = threading.Thread(target=run)
    thread.start()
    if mode == "S06_CANCEL":
        time.sleep(0.5)
        compiler.cancel()
    thread.join(timeout=8)
    assert not thread.is_alive()
    result = holder[0]
    assert result.exit_code != 0  # type: ignore[attr-defined]
    assert result.proof_audit.status is ProofAuditStatus.INCOMPLETE  # type: ignore[attr-defined]
    assert _remaining_containers() == []
