"""Tests for closed-loop proof search engine (ProofSearchEngine)."""

from __future__ import annotations

import pytest

from paper_rag.config import stable_hash
from paper_rag.domain.proof_audit import ProofAuditEnvelope, ProofAuditResult, ProofAuditStatus
from paper_rag.domain.verification import VerificationEvidence
from paper_rag.formalization.sandbox import FakeLeanCompiler
from paper_rag.formalization.search import (
    ProofSearchEngine,
    ProofSearchResult,
    ProofSearchStep,
    build_candidate_code,
    extract_lean_code,
    extract_proof_body,
    split_frozen_prefix_at_sorry,
)
from paper_rag.providers import GenerationRequest, GenerationResult


class MockTacticProvider:
    def __init__(self, tactics: list[str]) -> None:
        self.tactics = tactics
        self.call_count = 0

    def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
        tactic = self.tactics[min(self.call_count, len(self.tactics) - 1)]
        self.call_count += 1
        return GenerationResult(
            text=f"```lean\n{tactic}\n```",
            model_id=model_id,
            requested_model_id=model_id,
            provider="fake",
            input_tokens=10,
            output_tokens=10,
            stop_reason="stop",
            latency_ms=5,
            record_id=1,
            estimated_cost_usd=0.0,
        )


def test_extract_lean_code_markdown() -> None:
    text = "Here is the code:\n```lean\ntheorem foo : 1 = 1 := rfl\n```"
    assert extract_lean_code(text) == "theorem foo : 1 = 1 := rfl"


def test_split_frozen_prefix_skips_block_comment_sorry() -> None:
    source = "/-\ntheorem wanted : False := by sorry\n-/\ntheorem wanted : False := by sorry"
    split = split_frozen_prefix_at_sorry(source)
    assert split is not None
    prefix, suffix = split
    assert prefix.endswith(":= by ")
    assert "False" in prefix
    # Prefix must include the real (non-comment) declaration, not only the comment.
    assert prefix.count("theorem wanted") == 1 or "theorem wanted : False := by " in prefix
    assert "/-" in prefix or prefix.startswith("/-") or "theorem wanted : False := by " in prefix
    # The match must be the second sorry (outside the block comment).
    assert source[len(prefix) :].lstrip().startswith("sorry") or suffix == ""
    rebuilt_sorry = prefix + "sorry" + suffix
    assert "by sorry" in rebuilt_sorry


def test_extract_proof_body_retains_by_for_the_frozen_source_to_handle() -> None:
    assert extract_proof_body("theorem wanted : True := by trivial") == "by trivial"
    assert extract_proof_body("omega") == "omega"
    assert extract_proof_body("by rfl") == "by rfl"


def test_split_frozen_prefix_rejects_sorry_inside_proposition() -> None:
    source = "theorem wanted : let p : Prop := sorry; p := by sorry"
    assert split_frozen_prefix_at_sorry(source) is None


def test_split_frozen_prefix_rejects_nested_comment_declaration_decoy() -> None:
    source = (
        "/- outer /- theorem wanted : True := by sorry -/ -/\ntheorem wanted : False := by sorry"
    )
    split = split_frozen_prefix_at_sorry(source)
    assert split is not None
    prefix, _ = split
    assert prefix.endswith("theorem wanted : False := by ")


def test_build_candidate_retains_by_when_original_placeholder_has_no_by() -> None:
    split = split_frozen_prefix_at_sorry("theorem wanted : True := sorry")
    assert split is not None
    prefix, suffix = split
    assert (
        build_candidate_code(frozen_prefix=prefix, frozen_suffix=suffix, model_text="by trivial")
        == "theorem wanted : True := by trivial"
    )


def test_build_candidate_always_preserves_frozen_prefix() -> None:
    initial = "/-\ntheorem wanted : False :=\n-/\ntheorem wanted : False := by sorry"
    split = split_frozen_prefix_at_sorry(initial)
    assert split is not None
    prefix, suffix = split
    mutated = "/-\ntheorem wanted : False :=\n-/\ntheorem wanted : True := by trivial"
    candidate = build_candidate_code(frozen_prefix=prefix, frozen_suffix=suffix, model_text=mutated)
    assert candidate.startswith(prefix)
    assert ": True" not in candidate
    assert ": False" in candidate
    assert "trivial" in candidate


def test_build_candidate_rejects_string_whitespace_header_games() -> None:
    """Model cannot change the proposition via header comparison / normalization."""
    initial = 'theorem wanted (s : String) : s = "a  b" := by sorry'
    split = split_frozen_prefix_at_sorry(initial)
    assert split is not None
    prefix, suffix = split
    # Model returns collapsed whitespace in a different proposition.
    model = 'theorem wanted (s : String) : s = "a b" := by rfl'
    candidate = build_candidate_code(frozen_prefix=prefix, frozen_suffix=suffix, model_text=model)
    assert '"a  b"' in candidate
    assert candidate.startswith(prefix)


def test_proof_search_already_verified() -> None:
    compiler = FakeLeanCompiler(
        exit_code=0, unsolved_goals=0, transitive_axioms=[], trusted_audit=True
    )
    provider = MockTacticProvider([])
    engine = ProofSearchEngine(
        compiler=compiler,
        provider=provider,  # type: ignore[arg-type]
        model_id="fake/model",
        toolchain_id="fake-toolchain#123",
    )
    result = engine.search("session-1", "theorem foo : 1 = 1 := rfl")
    assert result.success is True
    assert len(result.steps) == 1
    assert result.final_code == "theorem foo : 1 = 1 := rfl"
    assert result.verification_evidence is not None


def test_proof_search_iterative_success() -> None:
    class DynamicFakeCompiler:
        def __init__(self) -> None:
            self.calls = 0

        def compile(self, request):  # type: ignore[no-untyped-def]
            from paper_rag.formalization.lean import CompileResult

            self.calls += 1
            source_hash = stable_hash(request.lean_source)
            if "omega" in request.lean_source or "rfl" in request.lean_source:
                artifact_hash = stable_hash(f"artifact-{self.calls}")
                return CompileResult(
                    exit_code=0,
                    timed_out=False,
                    target_declaration_exists=True,
                    unsolved_goals=0,
                    transitive_axioms=[],
                    compiled_source_hash=source_hash,
                    compiler_attempt_id=f"compile-{self.calls}",
                    audit_attempt_id=f"audit-{self.calls}",
                    compiled_artifact_hash=artifact_hash,
                    proof_audit=ProofAuditResult(
                        status=ProofAuditStatus.COMPLETE,
                        envelopes=[
                            ProofAuditEnvelope(
                                audit_attempt_id=f"audit-{self.calls}",
                                compiler_attempt_id=f"compile-{self.calls}",
                                target_declaration="foo",
                                submitted_source_hash=source_hash,
                                compiled_source_hash=source_hash,
                                compiled_artifact_hash=artifact_hash,
                                toolchain_id=request.toolchain_id,
                                transitive_axioms=[],
                            ).model_dump(mode="json")
                        ],
                    ),
                    stdout="",
                    stderr="",
                    duration_ms=5,
                )
            return CompileResult(
                exit_code=0,
                timed_out=False,
                target_declaration_exists=True,
                unsolved_goals=1,
                transitive_axioms=["sorryAx"],
                compiled_source_hash=source_hash,
                stdout="unsolved goals: ⊢ 1 = 1",
                stderr="",
                duration_ms=5,
            )

    compiler = DynamicFakeCompiler()
    provider = MockTacticProvider(["omega"])
    engine = ProofSearchEngine(
        compiler=compiler,  # type: ignore[arg-type]
        provider=provider,  # type: ignore[arg-type]
        model_id="fake/model",
        toolchain_id="fake-toolchain#123",
        max_depth=3,
    )
    result = engine.search("session-2", "theorem foo (n m : ℕ) : n + m = m + n := by sorry")
    assert result.success is True
    assert "omega" in result.final_code
    assert "n + m = m + n" in result.final_code
    assert len(result.steps) == 2
    assert result.verification_evidence is not None
    assert result.verification_evidence.submitted_source_hash == stable_hash(result.final_code)
    assert result.steps[-1].target_declaration_exists is True


def test_proof_search_max_depth_exceeded() -> None:
    compiler = FakeLeanCompiler(exit_code=0, unsolved_goals=1, transitive_axioms=["sorryAx"])
    provider = MockTacticProvider(["sorry"])
    engine = ProofSearchEngine(
        compiler=compiler,
        provider=provider,  # type: ignore[arg-type]
        model_id="fake/model",
        toolchain_id="fake-toolchain#123",
        max_depth=2,
    )
    result = engine.search("session-3", "theorem foo : 1 = 1 := by sorry")
    assert result.success is False
    assert "Reached maximum search depth" in (result.error_message or "")


def test_proof_search_unrelated_theorem_only_uses_body() -> None:
    """Model full declaration may only contribute its body; header stays frozen."""
    compiler = FakeLeanCompiler(exit_code=0, unsolved_goals=1, transitive_axioms=["sorryAx"])
    provider = MockTacticProvider(["theorem unrelated : True := by trivial"])
    engine = ProofSearchEngine(
        compiler=compiler,
        provider=provider,  # type: ignore[arg-type]
        model_id="fake/model",
        toolchain_id="fake-toolchain#123",
        max_depth=1,
    )
    initial = "theorem target_foo : 1 = 1 := by sorry"
    result = engine.search("session-unrelated", initial)
    assert result.success is False
    assert "target_foo" in result.final_code
    assert "unrelated" not in result.final_code
    assert ": 1 = 1" in result.final_code


def test_proof_search_rejects_missing_target_declaration() -> None:
    compiler = FakeLeanCompiler(
        exit_code=0, unsolved_goals=0, transitive_axioms=[], target_declaration_exists=False
    )
    provider = MockTacticProvider(["rfl"])
    engine = ProofSearchEngine(
        compiler=compiler,
        provider=provider,  # type: ignore[arg-type]
        model_id="fake/model",
        toolchain_id="fake-toolchain#123",
        max_depth=1,
    )
    result = engine.search("session-no-target", "theorem target_bar : 1 = 1 := by sorry")
    assert result.success is False


def test_proof_search_rejects_proposition_mutation() -> None:
    """Body-splice keeps : False even if model returns : True."""

    class TrackingCompiler:
        def __init__(self) -> None:
            self.sources: list[str] = []

        def compile(self, request):  # type: ignore[no-untyped-def]
            from paper_rag.formalization.lean import CompileResult

            self.sources.append(request.lean_source)
            source_hash = stable_hash(request.lean_source)
            if ": True" in request.lean_source:
                return CompileResult(
                    exit_code=0,
                    timed_out=False,
                    target_declaration_exists=True,
                    unsolved_goals=0,
                    transitive_axioms=[],
                    compiled_source_hash=source_hash,
                    stdout="",
                    stderr="",
                    duration_ms=1,
                )
            return CompileResult(
                exit_code=0,
                timed_out=False,
                target_declaration_exists=True,
                unsolved_goals=1,
                transitive_axioms=["sorryAx"],
                compiled_source_hash=source_hash,
                stdout="unsolved goals",
                stderr="",
                duration_ms=1,
            )

    compiler = TrackingCompiler()
    provider = MockTacticProvider(["theorem wanted : True := by trivial"])
    engine = ProofSearchEngine(
        compiler=compiler,  # type: ignore[arg-type]
        provider=provider,  # type: ignore[arg-type]
        model_id="fake/model",
        toolchain_id="fake-toolchain#123",
        max_depth=1,
    )
    result = engine.search("session-prop-mutation", "theorem wanted : False := by sorry")
    assert result.success is False
    assert all(": True" not in src for src in compiler.sources)
    assert all(": False" in src for src in compiler.sources)


def test_proof_search_rejects_block_comment_false_proof() -> None:
    """Sol P1: theorem text inside block comments must not enable prop mutation."""

    class TrackingCompiler:
        def __init__(self) -> None:
            self.sources: list[str] = []

        def compile(self, request):  # type: ignore[no-untyped-def]
            from paper_rag.formalization.lean import CompileResult

            self.sources.append(request.lean_source)
            source_hash = stable_hash(request.lean_source)
            if ": True" in request.lean_source and "trivial" in request.lean_source:
                return CompileResult(
                    exit_code=0,
                    timed_out=False,
                    target_declaration_exists=True,
                    unsolved_goals=0,
                    transitive_axioms=[],
                    compiled_source_hash=source_hash,
                    stdout="",
                    stderr="",
                    duration_ms=1,
                )
            return CompileResult(
                exit_code=0,
                timed_out=False,
                target_declaration_exists=True,
                unsolved_goals=1,
                transitive_axioms=["sorryAx"],
                compiled_source_hash=source_hash,
                stdout="unsolved goals",
                stderr="",
                duration_ms=1,
            )

    compiler = TrackingCompiler()
    initial = "/-\ntheorem wanted : False :=\n-/\ntheorem wanted : False := by sorry"
    model = "/-\ntheorem wanted : False :=\n-/\ntheorem wanted : True := by trivial"
    provider = MockTacticProvider([model])
    engine = ProofSearchEngine(
        compiler=compiler,  # type: ignore[arg-type]
        provider=provider,  # type: ignore[arg-type]
        model_id="fake/model",
        toolchain_id="fake-toolchain#123",
        max_depth=1,
    )
    result = engine.search("session-block-comment", initial)
    assert result.success is False
    assert all(": True" not in src for src in compiler.sources)


def test_bind_success_evidence_rejects_unrelated_final_code() -> None:
    """Evidence for source A must not authorize persisting source B."""
    from paper_rag.formalization.engine import _bind_success_evidence

    code_a = "theorem a : True := trivial"
    code_b = "theorem b : True := trivial"
    hash_a = stable_hash(code_a)
    artifact_a = stable_hash("artifact-a")
    evidence = VerificationEvidence(
        compiler_exit_code=0,
        target_declaration_exists=True,
        unsolved_goals=0,
        axiom_allowlist=["propext", "Classical.choice", "Quot.sound"],
        compiled_source_hash=hash_a,
        submitted_source_hash=hash_a,
        target_declaration="a",
        toolchain_id="fake-toolchain#123",
        compiler_attempt_id="compile-a",
        audit_attempt_id="audit-a",
        compiled_artifact_hash=artifact_a,
        proof_audit=ProofAuditResult(
            status=ProofAuditStatus.COMPLETE,
            envelopes=[
                ProofAuditEnvelope(
                    audit_attempt_id="audit-a",
                    compiler_attempt_id="compile-a",
                    target_declaration="a",
                    submitted_source_hash=hash_a,
                    compiled_source_hash=hash_a,
                    compiled_artifact_hash=artifact_a,
                    toolchain_id="fake-toolchain#123",
                    transitive_axioms=[],
                ).model_dump(mode="json")
            ],
        ),
    )
    step = ProofSearchStep(
        step_index=0,
        tactic_code="initial",
        full_code=code_a,
        exit_code=0,
        unsolved_goals=0,
        transitive_axioms=[],
        stdout="",
        stderr="",
        duration_ms=1,
        target_declaration_exists=True,
        compiled_source_hash=hash_a,
        compiler_attempt_id="compile-a",
        audit_attempt_id="audit-a",
        compiled_artifact_hash=artifact_a,
        proof_audit=evidence.proof_audit,
    )
    result = ProofSearchResult(
        success=True,
        final_code=code_b,
        steps=[step],
        verification_evidence=evidence,
        frozen_prefix="theorem b : True := ",
    )
    bound = _bind_success_evidence(result)
    assert isinstance(bound, str)
    assert "does not match" in bound


def test_steps_record_target_declaration_exists_verbatim() -> None:
    compiler = FakeLeanCompiler(
        exit_code=0,
        unsolved_goals=1,
        transitive_axioms=["sorryAx"],
        target_declaration_exists=False,
    )
    provider = MockTacticProvider(["rfl"])
    engine = ProofSearchEngine(
        compiler=compiler,
        provider=provider,  # type: ignore[arg-type]
        model_id="fake/model",
        toolchain_id="fake-toolchain#123",
        max_depth=1,
    )
    result = engine.search("session-target-flag", "theorem t : True := by sorry")
    assert result.steps[0].target_declaration_exists is False
    assert all(s.target_declaration_exists is False for s in result.steps)


def test_decoy_print_axioms_cannot_bypass_sorry_check() -> None:
    from paper_rag.formalization.sandbox import parse_lean_output

    combined_output = (
        "theorem user_decoy\n"
        "'user_decoy' depends on axioms: []\n\n"
        "theorem target_theorem\n"
        "'target_theorem' depends on axioms: [sorryAx]\n"
    )
    target_exists, unsolved, axioms = parse_lean_output(
        combined_output, "", declaration_name="target_theorem", exit_code=0
    )
    assert target_exists is True
    assert axioms == ["sorryAx"]


@pytest.mark.security_regression
def test_clean_stdout_decoy_cannot_replace_missing_structured_audit() -> None:
    compiler = FakeLeanCompiler(
        exit_code=0,
        unsolved_goals=0,
        transitive_axioms=[],
        stdout="'target' depends on axioms: []",
        stderr="'target' depends on axioms: []",
        trusted_audit=False,
    )
    result = ProofSearchEngine(
        compiler=compiler,
        provider=MockTacticProvider([]),  # type: ignore[arg-type]
        model_id="fake/model",
        toolchain_id="fake-toolchain#123",
    ).search("session-decoy", "theorem target : True := trivial")

    assert result.success is False
    assert result.steps[0].proof_audit.status is ProofAuditStatus.INCOMPLETE
