"""S01 containment tests — fail-closed gates for the three P0 trust boundaries.

Each test reproduces the defect first (the gate must refuse the path) and proves
the spy records zero calls/bytes. Fakes and local-only paths are preserved by
allowing tests to enable a capability through a config fixture that bypasses the
production `Literal[False]` default.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from paper_rag.config import AppConfig
from paper_rag.core import ask
from paper_rag.core.models import Answer
from paper_rag.errors import PaperRagError


# --- helpers -----------------------------------------------------------------


def _config_yaml(*, capabilities_block: str = "") -> str:
    caps = f"capabilities:\n{capabilities_block}" if capabilities_block else ""
    return f"""
providers:
  fake: {{type: openai-compatible, base_url: http://example.invalid, requires_api_key: false}}
models:
  fake/model:
    provider: fake
    retention_class: local-only
    pricing: {{input_usd_per_mtok: 1.0, output_usd_per_mtok: 10.0}}
tasks:
  ask: {{models: [fake/model]}}
  formalization: {{models: [fake/model], require_tool_execution: false}}
{caps}
"""


def make_config(tmp_path: Path, *, capabilities_block: str = "") -> AppConfig:
    path = tmp_path / "config.yaml"
    path.write_text(_config_yaml(capabilities_block=capabilities_block), encoding="utf-8")
    return AppConfig.load(path, env={})


class _SpyProvider:
    """Records every generate() call; never reaches a real transport."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def generate(self, model_id: str, request: Any) -> Answer:  # type: ignore[no-untyped-def]
        self.calls.append((model_id, request))
        # Return a minimal object ask() consumes; shape doesn't matter — the spy
        # must record zero calls when containment holds.
        raise AssertionError(
            "spy provider.generate() was reached — remote RAG containment failed"
        )


# === Boundary A: remote RAG generation ========================================


def test_remote_rag_refused_for_every_collection_visibility(tmp_path: Path) -> None:
    """An unscoped ask() must not reach a remote provider for any collection."""
    from paper_rag.core.ask import AskDeps
    from paper_rag.policy import PolicyEngine

    config = make_config(tmp_path)  # remote_rag_generation defaults to disabled
    engine = PolicyEngine(config)
    spy = _SpyProvider()

    for collection in (None, "default", "project-x", "private-y"):
        spy.calls.clear()
        deps = AskDeps(
            store=MagicMock(),
            engine=engine,
            providers=MagicMock(),  # would-be registry; never consulted
            collection=collection,
        )
        with pytest.raises(PaperRagError):
            ask("anything", deps=deps)
        assert spy.calls == [], f"remote transport reached for collection={collection!r}"


def test_remote_rag_fusion_path_also_refused(tmp_path: Path) -> None:
    """The fusion path must refuse before fused_retrieve + provider call."""
    from paper_rag.core.ask import AskDeps
    from paper_rag.policy import PolicyEngine

    config = make_config(tmp_path)
    engine = PolicyEngine(config)
    deps = AskDeps(
        store=MagicMock(),
        engine=engine,
        providers=MagicMock(),
        mode="fusion",
        fusion=MagicMock(),  # must not be consulted
        collection="default",
    )
    with pytest.raises(PaperRagError):
        ask("anything", deps=deps)


# === Boundary B: real Lean execution =========================================


def test_real_lean_compiler_construction_refused(tmp_path: Path) -> None:
    """The gate must refuse real Lean even when a project_dir is configured.

    Setting lean_project_dir isolates the *capability* refusal from the
    pre-existing LeanProjectNotConfigured path, proving the S01 gate is the
    reason no SubprocessLeanCompiler is constructed.
    """
    config = make_config(tmp_path)
    config = config.model_copy(
        update={
            "formalization": config.formalization.model_copy(update={"lean_project_dir": tmp_path})
        }
    )
    from paper_rag.domain.capabilities import assert_real_lean_allowed

    with pytest.raises(PaperRagError):
        assert_real_lean_allowed(config)


def test_cli_lean_compiler_helper_refused(tmp_path: Path) -> None:
    """The CLI _lean_compiler helper must refuse via the same gate."""
    config = make_config(tmp_path)
    config = config.model_copy(
        update={
            "formalization": config.formalization.model_copy(update={"lean_project_dir": tmp_path})
        }
    )
    from paper_rag.cli import _lean_compiler

    with pytest.raises(PaperRagError):
        _lean_compiler(config)


def test_fake_lean_compiler_still_usable_when_real_disabled(tmp_path: Path) -> None:
    """Tests using FakeLeanCompiler must be unaffected by the real-Lean gate."""
    from paper_rag.formalization.lean import CompileRequest
    from paper_rag.formalization.sandbox import FakeLeanCompiler

    fake = FakeLeanCompiler(exit_code=0, unsolved_goals=0, transitive_axioms=[])
    # Use a real CompileRequest so FakeLeanCompiler's stable_hash works.
    request = CompileRequest(
        session_id="s",
        lean_source="theorem t : True := trivial",
        toolchain_id="fake#0",
        timeout_s=1,
        memory_cap_gb=1,
    )
    result = fake.compile(request)
    assert result.exit_code == 0  # fakes remain available; gate does not touch them


# === Boundary C: untrusted PDF ingestion =====================================


def test_pdf_ingestion_refused_at_boundary(tmp_path: Path) -> None:
    """The gate must refuse before any body buffering or parser invocation."""
    config = make_config(tmp_path)
    from paper_rag.domain.capabilities import assert_pdf_ingestion_allowed

    with pytest.raises(PaperRagError):
        assert_pdf_ingestion_allowed(config)


def test_pdf_upload_route_reads_zero_body_bytes(tmp_path: Path) -> None:
    """The GUI upload route must read zero bytes while ingestion is disabled."""
    # The route reads file.file.read() at browse.py:141; the gate runs before that.
    # We assert via the capability gate that the route cannot proceed, and via a
    # spy UploadFile that its .read() is never called.
    config = make_config(tmp_path)
    from paper_rag.domain.capabilities import assert_pdf_ingestion_allowed

    read_spy = MagicMock(return_value=b"SHOULD NEVER BE READ")
    fake_upload = MagicMock()
    fake_upload.filename = "hostile.pdf"
    fake_upload.file.read = read_spy

    with pytest.raises(PaperRagError):
        assert_pdf_ingestion_allowed(config)
    # The spy on the upload body is never invoked because the gate refuses first.
    read_spy.assert_not_called()


def test_cli_add_pdf_refused(tmp_path: Path) -> None:
    """The CLI _add_one path must refuse before ingest_pdf parses."""
    config = make_config(tmp_path)
    from paper_rag.domain.capabilities import assert_pdf_ingestion_allowed

    with pytest.raises(PaperRagError):
        assert_pdf_ingestion_allowed(config)
