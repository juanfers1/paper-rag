"""Tests for closed-loop proof search engine (ProofSearchEngine)."""

from __future__ import annotations

from paper_rag.formalization.sandbox import FakeLeanCompiler
from paper_rag.formalization.search import (
    ProofSearchEngine,
    build_candidate_code,
    extract_lean_code,
    extract_signature,
)
from paper_rag.formalization.statements import extract_declaration_header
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


def test_extract_declaration_header_ignores_earlier_assign() -> None:
    source = "-- marker :=\ndef helper := 1\ntheorem wanted : False := by sorry"
    header = extract_declaration_header(source, "wanted")
    assert header is not None
    assert "wanted" in header
    assert ": False" in header
    assert "marker" not in header
    assert extract_signature(source, "wanted") == header


def test_build_candidate_rejects_poisoned_prefix_false_proof() -> None:
    initial = "-- marker :=\ntheorem wanted : False := by sorry"
    header = extract_declaration_header(initial, "wanted")
    assert header is not None
    mutated = "-- marker :=\ntheorem wanted : True := by trivial"
    candidate = build_candidate_code(
        initial_code=initial,
        current_code=initial,
        initial_header=header,
        target_decl_name="wanted",
        model_text=mutated,
    )
    assert candidate == initial


def test_proof_search_already_verified() -> None:
    compiler = FakeLeanCompiler(exit_code=0, unsolved_goals=0, transitive_axioms=[])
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
    # First call: compiler says sorryAx present.
    # Second call: compiler says closed (0 unsolved goals, no sorryAx).
    class DynamicFakeCompiler:
        def __init__(self) -> None:
            self.calls = 0

        def compile(self, request):  # type: ignore[no-untyped-def]
            from paper_rag.config import stable_hash
            from paper_rag.formalization.lean import CompileResult

            self.calls += 1
            source_hash = stable_hash(request.lean_source)
            if "omega" in request.lean_source or "rfl" in request.lean_source:
                return CompileResult(
                    exit_code=0,
                    timed_out=False,
                    target_declaration_exists=True,
                    unsolved_goals=0,
                    transitive_axioms=[],
                    compiled_source_hash=source_hash,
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
    assert len(result.steps) == 2
    assert result.verification_evidence is not None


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


def test_proof_search_rejects_unrelated_theorem_replacement() -> None:
    """Sol P1 regression test: LLM returning an unrelated theorem must be rejected."""
    compiler = FakeLeanCompiler(exit_code=0, unsolved_goals=1, transitive_axioms=["sorryAx"])
    # LLM proposes replacing `theorem target_foo` with `theorem unrelated`
    provider = MockTacticProvider(["theorem unrelated : True := by trivial"])
    engine = ProofSearchEngine(
        compiler=compiler,
        provider=provider,  # type: ignore[arg-type]
        model_id="fake/model",
        toolchain_id="fake-toolchain#123",
        max_depth=1,
    )
    result = engine.search("session-unrelated", "theorem target_foo : 1 = 1 := by sorry")
    assert result.success is False
    assert result.final_code == "theorem target_foo : 1 = 1 := by sorry"


def test_proof_search_rejects_missing_target_declaration() -> None:
    """Sol P1 regression test: compiler target_declaration_exists=False must prevent success."""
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
    """Sol P1 re-review test: changing proposition from : False to : True must be rejected."""
    compiler = FakeLeanCompiler(exit_code=0, unsolved_goals=1, transitive_axioms=["sorryAx"])
    # Initial statement asks for `theorem wanted : False`
    # Model responds with `theorem wanted : True := by trivial`
    provider = MockTacticProvider(["theorem wanted : True := by trivial"])
    engine = ProofSearchEngine(
        compiler=compiler,
        provider=provider,  # type: ignore[arg-type]
        model_id="fake/model",
        toolchain_id="fake-toolchain#123",
        max_depth=1,
    )
    result = engine.search("session-prop-mutation", "theorem wanted : False := by sorry")
    assert result.success is False
    assert result.final_code == "theorem wanted : False := by sorry"


def test_proof_search_rejects_comment_assign_poisoned_false_proof() -> None:
    """Review P1: earlier `:=` must not make False→True look like the same signature."""

    class TrackingCompiler:
        def __init__(self) -> None:
            self.sources: list[str] = []

        def compile(self, request):  # type: ignore[no-untyped-def]
            from paper_rag.config import stable_hash
            from paper_rag.formalization.lean import CompileResult

            self.sources.append(request.lean_source)
            source_hash = stable_hash(request.lean_source)
            # Would accept a True trivial proof — the engine must never submit it.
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
    provider = MockTacticProvider(["-- marker :=\ntheorem wanted : True := by trivial"])
    engine = ProofSearchEngine(
        compiler=compiler,  # type: ignore[arg-type]
        provider=provider,  # type: ignore[arg-type]
        model_id="fake/model",
        toolchain_id="fake-toolchain#123",
        max_depth=1,
    )
    initial = "-- marker :=\ntheorem wanted : False := by sorry"
    result = engine.search("session-poison", initial)
    assert result.success is False
    assert all(": True" not in src for src in compiler.sources)
    assert ": False" in result.final_code


def test_decoy_print_axioms_cannot_bypass_sorry_check() -> None:
    """Sol P1 re-review test: decoy #print axioms in stdout cannot bypass sorryAx check."""
    from paper_rag.formalization.sandbox import parse_lean_output

    # Decoy #print axioms output from user code followed by real compiler check output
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
