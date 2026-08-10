from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from paper_rag.config import stable_hash
from paper_rag.config.schema import FormalizationConfig
from paper_rag.errors import LeanToolchainError
from paper_rag.formalization.lean import CompileRequest
from paper_rag.formalization.sandbox import (
    FakeLeanCompiler,
    LeanSandboxSettings,
    SubprocessLeanCompiler,
    build_network_prefix,
    parse_lean_output,
    resolve_toolchain_id,
    run_sandboxed,
    toolchain_available,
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


def settings_for(project_dir: Path, **overrides: object) -> LeanSandboxSettings:
    params: dict[str, object] = {
        "project_dir": project_dir,
        "toolchain": TOOLCHAIN,
        "lake_bin": "sh",  # a binary that actually resolves on PATH in tests
    }
    params.update(overrides)
    return LeanSandboxSettings(**params)  # type: ignore[arg-type]


def make_request(
    project_dir: Path, *, source: str = SORRY_SOURCE, **overrides: object
) -> CompileRequest:
    params: dict[str, object] = {
        "session_id": "session-1",
        "lean_source": source,
        "toolchain_id": resolve_toolchain_id(project_dir),
        "timeout_s": 60,
        "memory_cap_gb": 4,
    }
    params.update(overrides)
    return CompileRequest(**params)  # type: ignore[arg-type]


def _no_run(*args: object, **kwargs: object) -> SimpleNamespace:
    raise AssertionError("runner must not be called when the sandbox refuses to run")


# --- toolchain identity (ADR-030) ---------------------------------------------------------


def test_resolve_toolchain_id_is_deterministic_and_manifest_sensitive(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    first = resolve_toolchain_id(project)
    assert first == resolve_toolchain_id(project)
    assert first.startswith(TOOLCHAIN + "#")

    (project / "lake-manifest.json").write_bytes(b'{"version": 7, "packages": [{"x": 1}]}')
    assert resolve_toolchain_id(project) != first


def test_resolve_toolchain_id_missing_files_raises(tmp_path: Path) -> None:
    with pytest.raises(LeanToolchainError):
        resolve_toolchain_id(tmp_path)


def test_toolchain_available_true_when_present_and_matching(tmp_path: Path) -> None:
    assert toolchain_available(settings_for(make_project(tmp_path))) is True


def test_toolchain_available_false_on_missing_dir(tmp_path: Path) -> None:
    assert toolchain_available(settings_for(tmp_path / "nope")) is False


def test_toolchain_available_false_on_version_mismatch(tmp_path: Path) -> None:
    project = make_project(tmp_path, toolchain="leanprover/lean4:v4.0.0")
    assert toolchain_available(settings_for(project)) is False


def test_toolchain_available_false_on_missing_manifest(tmp_path: Path) -> None:
    (tmp_path / "lean-toolchain").write_text(TOOLCHAIN, encoding="utf-8")
    assert toolchain_available(settings_for(tmp_path)) is False


def test_toolchain_available_false_when_lake_bin_missing(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    assert toolchain_available(settings_for(project, lake_bin="paper-rag-no-such-binary")) is False


# --- refusal (ADR-030) --------------------------------------------------------------------


def test_compile_refuses_when_toolchain_absent(tmp_path: Path) -> None:
    compiler = SubprocessLeanCompiler(settings_for(tmp_path), runner=_no_run)
    request = CompileRequest(
        session_id="s",
        lean_source=SORRY_SOURCE,
        toolchain_id="anything",
        timeout_s=1,
        memory_cap_gb=1,
    )
    with pytest.raises(LeanToolchainError, match="unavailable"):
        compiler.compile(request)


def test_compile_refuses_on_toolchain_id_mismatch(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    compiler = SubprocessLeanCompiler(settings_for(project), runner=_no_run)
    request = make_request(project, toolchain_id="leanprover/lean4:v4.25.0#deadbeefcafe")
    with pytest.raises(LeanToolchainError, match="does not match"):
        compiler.compile(request)


# --- compile flow with an injected runner -------------------------------------------------


def test_compile_happy_path_assembles_command_and_cleans_up(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    captured: dict[str, object] = {}

    def fake_runner(argv, *, cwd, env, timeout_s, memory_cap_gb, network_disabled):  # type: ignore[no-untyped-def]
        captured.update(
            argv=list(argv),
            cwd=cwd,
            env=env,
            timeout_s=timeout_s,
            memory_cap_gb=memory_cap_gb,
            network_disabled=network_disabled,
        )
        # the scratch file exists while the compiler is running
        assert Path(argv[-1]).is_file()
        return SimpleNamespace(
            exit_code=0,
            timed_out=False,
            stdout="'foo' depends on axioms: [sorryAx]",
            stderr="",
            duration_ms=12,
        )

    request = make_request(project, timeout_s=30, memory_cap_gb=2)
    result = SubprocessLeanCompiler(settings_for(project), runner=fake_runner).compile(request)

    assert result.exit_code == 0
    assert result.timed_out is False
    assert result.target_declaration_exists is True
    assert result.transitive_axioms == ["sorryAx"]
    assert result.compiled_source_hash == stable_hash(request.lean_source)
    assert result.duration_ms == 12

    argv = captured["argv"]
    assert isinstance(argv, list)
    assert argv[0].endswith("sh")  # lake_bin resolved to an absolute path
    assert argv[1:3] == ["env", "lean"]
    assert captured["cwd"] == str(project)
    assert captured["timeout_s"] == 30
    assert captured["memory_cap_gb"] == 2
    assert captured["network_disabled"] is True
    assert set(captured["env"]) == {"HOME", "PATH"}  # minimal fixed environment (ADR-033)

    # scratch file removed afterward
    assert [p.name for p in project.iterdir() if p.name.startswith("_paper_rag_elab_")] == []


def test_compile_records_timeout_without_coercing_exit_code(tmp_path: Path) -> None:
    project = make_project(tmp_path)

    def timed_out_runner(argv, **kwargs):  # type: ignore[no-untyped-def]
        return SimpleNamespace(exit_code=-9, timed_out=True, stdout="", stderr="", duration_ms=1000)

    result = SubprocessLeanCompiler(settings_for(project), runner=timed_out_runner).compile(
        make_request(project)
    )
    assert result.timed_out is True
    assert result.exit_code == -9
    assert result.target_declaration_exists is False


# --- output parsing -----------------------------------------------------------------------


def test_parse_lean_output_clean_sorry() -> None:
    exists, unsolved, axioms = parse_lean_output(
        "'foo' depends on axioms: [sorryAx]", "", declaration_name="foo", exit_code=0
    )
    assert exists is True
    assert unsolved == 0
    assert axioms == ["sorryAx"]


def test_parse_lean_output_unknown_declaration() -> None:
    exists, _, _ = parse_lean_output(
        "", "error: unknown constant 'foo'", declaration_name="foo", exit_code=1
    )
    assert exists is False


def test_parse_lean_output_counts_unsolved_goals() -> None:
    stderr = "error: unsolved goals\n⊢ p\nerror: unsolved goals\n⊢ q"
    exists, unsolved, _ = parse_lean_output(stderr, "", declaration_name="foo", exit_code=1)
    assert exists is False
    assert unsolved == 2


def test_parse_lean_output_no_axioms() -> None:
    _, _, axioms = parse_lean_output(
        "'foo' does not depend on any axioms", "", declaration_name="foo", exit_code=0
    )
    assert axioms == []


def test_parse_lean_output_multiple_axioms() -> None:
    _, _, axioms = parse_lean_output(
        "'foo' depends on axioms: [propext, Classical.choice, sorryAx]",
        "",
        declaration_name="foo",
        exit_code=0,
    )
    assert axioms == ["propext", "Classical.choice", "sorryAx"]


# --- network prefix assembly (ADR-033) ----------------------------------------------------


def test_build_network_prefix_disabled_is_empty() -> None:
    assert build_network_prefix(False) == []


def test_build_network_prefix_linux_uses_unshare() -> None:
    prefix = build_network_prefix(True, platform="linux", which=lambda name: "/usr/bin/" + name)
    assert prefix == ["unshare", "--net", "--"]


def test_build_network_prefix_macos_uses_sandbox_exec() -> None:
    prefix = build_network_prefix(True, platform="darwin", which=lambda name: "/usr/bin/" + name)
    assert prefix[:2] == ["sandbox-exec", "-p"]


def test_build_network_prefix_falls_back_when_mechanism_absent() -> None:
    assert build_network_prefix(True, platform="linux", which=lambda name: None) == []


# --- real subprocess mechanics (no Lean needed) -------------------------------------------


def _clean_env(tmp_path: Path) -> dict[str, str]:
    return {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}


def test_run_sandboxed_times_out_and_kills(tmp_path: Path) -> None:
    sleep = shutil.which("sleep")
    assert sleep is not None
    start = time.perf_counter()
    raw = run_sandboxed(
        [sleep, "5"],
        cwd=str(tmp_path),
        env=_clean_env(tmp_path),
        timeout_s=1,
        memory_cap_gb=4,
        network_disabled=False,
    )
    elapsed = time.perf_counter() - start
    assert raw.timed_out is True
    assert elapsed < 4  # killed promptly rather than waiting the full 5s


def test_run_sandboxed_captures_streams_and_exit(tmp_path: Path) -> None:
    code = "import sys; sys.stdout.write('OUT'); sys.stderr.write('ERR'); sys.exit(3)"
    raw = run_sandboxed(
        [sys.executable, "-c", code],
        cwd=str(tmp_path),
        env=_clean_env(tmp_path),
        timeout_s=10,
        memory_cap_gb=4,
        network_disabled=False,
    )
    assert raw.exit_code == 3
    assert raw.stdout == "OUT"
    assert "ERR" in raw.stderr
    assert raw.timed_out is False


def test_run_sandboxed_applies_cpu_rlimit(tmp_path: Path) -> None:
    code = "import resource; print(resource.getrlimit(resource.RLIMIT_CPU)[0])"
    raw = run_sandboxed(
        [sys.executable, "-c", code],
        cwd=str(tmp_path),
        env=_clean_env(tmp_path),
        timeout_s=5,
        memory_cap_gb=8,
        network_disabled=False,
    )
    assert raw.exit_code == 0
    assert raw.stdout.strip() == "6"  # timeout_s + 1, proving preexec_fn applied the limit


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="RLIMIT_AS enforcement is exact on Linux only"
)
def test_run_sandboxed_applies_memory_rlimit_on_linux(tmp_path: Path) -> None:
    code = "import resource; print(resource.getrlimit(resource.RLIMIT_AS)[0])"
    raw = run_sandboxed(
        [sys.executable, "-c", code],
        cwd=str(tmp_path),
        env=_clean_env(tmp_path),
        timeout_s=5,
        memory_cap_gb=8,
        network_disabled=False,
    )
    assert raw.exit_code == 0
    assert raw.stdout.strip() == str(8 * 1024**3)


# --- FakeLeanCompiler ---------------------------------------------------------------------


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
    assert result.exit_code == 0
    assert result.timed_out is False
    assert result.target_declaration_exists is True
    assert result.transitive_axioms == ["sorryAx"]
    assert result.proof_audit.status.value == "incomplete"
    assert result.proof_audit.envelopes == []
    assert result.compiled_source_hash == stable_hash(request.lean_source)
    assert fake.requests == [request]


def test_fake_lean_compiler_can_simulate_failure() -> None:
    fake = FakeLeanCompiler(
        exit_code=1, timed_out=True, target_declaration_exists=False, transitive_axioms=()
    )
    result = fake.compile(
        CompileRequest(
            session_id="s", lean_source=SORRY_SOURCE, toolchain_id="x", timeout_s=1, memory_cap_gb=1
        )
    )
    assert result.exit_code == 1
    assert result.timed_out is True
    assert result.target_declaration_exists is False
    assert result.transitive_axioms == []


def test_settings_from_config_maps_pinned_fields(tmp_path: Path) -> None:
    settings = LeanSandboxSettings.from_config(FormalizationConfig(), tmp_path)
    assert settings.project_dir == tmp_path
    assert settings.toolchain == FormalizationConfig().lean_toolchain
    assert settings.network_disabled is True
    assert settings.refuse_if_toolchain_absent is True
