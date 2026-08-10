from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from paper_rag.collection_scope import resolve_collection_scope
from paper_rag.config import AppConfig, stable_hash
from paper_rag.db import (
    CompilerRunsRepo,
    Database,
    FormalizationSessionsRepo,
    JobsRepo,
    ProviderCallsRepo,
    SourceDocumentsRepo,
    ensure_bootstrap,
)
from paper_rag.domain.proof_audit import ProofAuditEnvelope, ProofAuditResult, ProofAuditStatus
from paper_rag.domain.verification import VerificationEvidence, VerificationStatus
from paper_rag.errors import ConfigError, FormalizationError, LeanToolchainError
from paper_rag.formalization import (
    CompileRequest,
    CompileResult,
    FakeLeanCompiler,
    FormalizationDeps,
    NormalizedInterpretation,
    confirm_interpretation,
    elaborate_statement,
    generate_statement,
    persist_proof_search_result,
    start_formalization,
)
from paper_rag.formalization.search import ProofSearchResult, ProofSearchStep
from paper_rag.policy import PolicyEngine
from paper_rag.providers import GenerationRequest, GenerationResult, ProviderRegistry, RetryPolicy


class QueueProvider:
    def __init__(self, outputs: list[str]) -> None:
        self.outputs = outputs
        self.calls = 0
        self.requests: list[GenerationRequest] = []

    def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
        self.calls += 1
        self.requests.append(request)
        if not self.outputs:
            raise AssertionError("fake provider output queue exhausted")
        return GenerationResult(
            text=self.outputs.pop(0),
            model_id=model_id,
            requested_model_id=model_id,
            provider="fake",
            input_tokens=100,
            output_tokens=20,
            stop_reason="stop",
            latency_ms=1,
            record_id=0,
        )


VALID_INTERPRETATION = json.dumps(
    {
        "informal_statement": "Every finite subgroup of a field's multiplicative group is cyclic.",
        "hypotheses": ["G is a finite subgroup of F*"],
        "conclusion": "G is cyclic",
        "math_objects": ["field", "subgroup"],
    }
)

VALID_STATEMENT = (
    "```lean\ntheorem finite_subgroup_cyclic (G : Type*) [Group G] : True := by sorry\n```"
)


def make_config(tmp_path: Path, *, cap: float = 1.0) -> AppConfig:
    path = tmp_path / "config.yaml"
    path.write_text(
        f"""
providers:
  fake: {{type: openai-compatible, base_url: http://example.invalid, requires_api_key: false}}
models:
  fake/model:
    provider: fake
    retention_class: local-only
    pricing: {{input_usd_per_mtok: 1.0, output_usd_per_mtok: 10.0}}
tasks:
  formalization: {{models: [fake/model], require_tool_execution: false}}
formalization:
  max_cost_per_session_usd: {cap}
""",
        encoding="utf-8",
    )
    return AppConfig.load(path, env={})


def formalization_env(tmp_path: Path, outputs: list[str], *, cap: float = 1.0):  # type: ignore[no-untyped-def]
    config = make_config(tmp_path, cap=cap)
    database = Database(tmp_path / "formalization.sqlite3")
    database.migrate()
    connection = database.connect()
    ids = ensure_bootstrap(connection, config)
    SourceDocumentsRepo(connection).upsert(
        collection_id=ids["default_collection_id"],
        external_id="formalization-fixture",
        title="Formalization fixture",
        content_hash="f" * 64,
    )
    scope = resolve_collection_scope(
        connection, project_id=ids["project_id"], collection_name="default"
    )
    jobs = JobsRepo(connection)
    calls = ProviderCallsRepo(connection)
    sessions = FormalizationSessionsRepo(connection)
    compiler_runs = CompilerRunsRepo(connection)
    provider = QueueProvider(outputs)

    def deps_for(selected_config: AppConfig = config) -> FormalizationDeps:
        def provider_factory() -> ProviderRegistry:
            return ProviderRegistry(
                selected_config,
                jobs,
                calls,
                {"fake": provider},
                project_id=ids["project_id"],
                prompt_version="interpretation_v1",
                retry=RetryPolicy(max_attempts=1),
            )

        return FormalizationDeps(
            config=selected_config,
            engine=PolicyEngine(selected_config),
            provider_factory=provider_factory,
            jobs=jobs,
            sessions=sessions,
            compiler_runs=compiler_runs,
            scope=scope,
            project_id=ids["project_id"],
        )

    return {
        "config": config,
        "jobs": jobs,
        "calls": calls,
        "sessions": sessions,
        "compiler_runs": compiler_runs,
        "provider": provider,
        "deps_for": deps_for,
    }


def test_start_formalization_proposes_interpretation(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION])
    deps = env["deps_for"]()

    step = start_formalization("Every finite subgroup of F* is cyclic.", deps=deps)

    assert step.status == VerificationStatus.INTERPRETATION_PROPOSED
    assert step.interpretation is not None
    assert step.interpretation.conclusion == "G is cyclic"
    assert env["provider"].calls == 1
    session = env["sessions"].get(step.session_id)
    assert session is not None
    assert session["status"] == "INTERPRETATION_PROPOSED"
    assert json.loads(session["interpretation_json"])["conclusion"] == "G is cyclic"


def test_start_formalization_rejects_blank_statement(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [])
    deps = env["deps_for"]()
    with pytest.raises(FormalizationError, match="non-empty statement"):
        start_formalization("   ", deps=deps)


def test_malformed_interpretation_response_marks_session_failed(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, ["not valid json"])
    deps = env["deps_for"]()

    step = start_formalization("An underspecified claim.", deps=deps)

    assert step.status == VerificationStatus.FAILED
    assert step.error_code == "MalformedInterpretation"
    session = env["sessions"].get(step.session_id)
    assert session["status"] == "FAILED"
    assert session["error_code"] == "MalformedInterpretation"


def test_confirm_interpretation_is_explicit_and_supports_edit(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION])
    deps = env["deps_for"]()
    started = start_formalization("Every finite subgroup of F* is cyclic.", deps=deps)

    confirmed = confirm_interpretation(started.session_id, deps=deps)
    assert confirmed.status == VerificationStatus.INTERPRETATION_CONFIRMED
    assert confirmed.interpretation == started.interpretation
    session = env["sessions"].get(started.session_id)
    assert session["status"] == "INTERPRETATION_CONFIRMED"

    # Confirming twice is not allowed: the transition requires INTERPRETATION_PROPOSED.
    with pytest.raises(FormalizationError, match="INTERPRETATION_PROPOSED"):
        confirm_interpretation(started.session_id, deps=deps)


def test_confirm_interpretation_accepts_an_edited_version(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION])
    deps = env["deps_for"]()
    started = start_formalization("Every finite subgroup of F* is cyclic.", deps=deps)

    edited = NormalizedInterpretation(
        informal_statement="Edited by the human reviewer.",
        hypotheses=["G is a finite subgroup of F*"],
        conclusion="G is cyclic (human-edited)",
        math_objects=["field", "subgroup"],
    )
    confirmed = confirm_interpretation(started.session_id, deps=deps, edited=edited)
    assert confirmed.interpretation == edited
    session = env["sessions"].get(started.session_id)
    assert json.loads(session["interpretation_json"])["conclusion"] == "G is cyclic (human-edited)"


def test_session_cost_cap_marks_session_failed_before_call(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION], cap=0.000001)
    deps = env["deps_for"]()

    step = start_formalization("Every finite subgroup of F* is cyclic.", deps=deps)

    assert step.status == VerificationStatus.FAILED
    assert step.error_code == "SessionCostCapExceeded"
    assert env["provider"].calls == 0
    session = env["sessions"].get(step.session_id)
    assert session["status"] == "FAILED"
    assert session["error_code"] == "SessionCostCapExceeded"
    # ADR-035: no PAUSED status exists; a new session (with a raised cap) is required.
    with pytest.raises(FormalizationError):
        confirm_interpretation(step.session_id, deps=deps)


def test_generate_statement_transitions_confirmed_to_generated(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION, VALID_STATEMENT])
    deps = env["deps_for"]()
    started = start_formalization("Every finite subgroup of F* is cyclic.", deps=deps)
    confirm_interpretation(started.session_id, deps=deps)

    step = generate_statement(started.session_id, deps=deps)

    assert step.status == VerificationStatus.STATEMENT_GENERATED
    assert step.generated_statement is not None
    assert step.generated_statement.declaration_name == "finite_subgroup_cyclic"
    assert "sorry" in step.generated_statement.lean_source
    assert env["provider"].calls == 2
    session = env["sessions"].get(started.session_id)
    assert session["status"] == "STATEMENT_GENERATED"
    assert (
        json.loads(session["generated_statement_json"])["declaration_name"]
        == "finite_subgroup_cyclic"
    )


def test_generate_statement_requires_confirmed_interpretation(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION])
    deps = env["deps_for"]()
    started = start_formalization("Every finite subgroup of F* is cyclic.", deps=deps)

    with pytest.raises(FormalizationError, match="INTERPRETATION_CONFIRMED"):
        generate_statement(started.session_id, deps=deps)


def test_malformed_statement_response_marks_session_failed(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION, "theorem t : True := trivial"])
    deps = env["deps_for"]()
    started = start_formalization("Every finite subgroup of F* is cyclic.", deps=deps)
    confirm_interpretation(started.session_id, deps=deps)

    step = generate_statement(started.session_id, deps=deps)

    assert step.status == VerificationStatus.FAILED
    assert step.error_code == "MalformedStatement"
    session = env["sessions"].get(started.session_id)
    assert session["status"] == "FAILED"
    assert session["error_code"] == "MalformedStatement"


def test_statement_generation_cost_cap_reuses_session_spend(tmp_path: Path) -> None:
    # Cap is high enough for interpretation's pre-call estimate alone but not for the
    # interpretation's actual spend plus the statement call's pre-call estimate.
    env = formalization_env(tmp_path, [VALID_INTERPRETATION, VALID_STATEMENT], cap=0.0208)
    deps = env["deps_for"]()
    started = start_formalization("Every finite subgroup of F* is cyclic.", deps=deps)
    assert started.status == VerificationStatus.INTERPRETATION_PROPOSED
    confirm_interpretation(started.session_id, deps=deps)

    step = generate_statement(started.session_id, deps=deps)

    assert step.status == VerificationStatus.FAILED
    assert step.error_code == "SessionCostCapExceeded"
    assert env["provider"].calls == 1  # only the interpretation call happened
    session = env["sessions"].get(started.session_id)
    assert session["status"] == "FAILED"


def test_deps_config_mismatch_is_rejected(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [])
    deps = env["deps_for"]()
    other_config = env["config"].model_copy(
        update={"formalization": env["config"].formalization.model_copy()}
    )
    # Force a genuine mismatch by hand-editing the copied config's hash-relevant content.
    other_config = AppConfig.model_validate(
        {**other_config.model_dump(mode="json"), "chunking": {"size": 999, "overlap": 1}}
    )
    bad_deps = FormalizationDeps(
        config=other_config,
        engine=deps.engine,
        provider_factory=deps.provider_factory,
        jobs=deps.jobs,
        sessions=deps.sessions,
        compiler_runs=deps.compiler_runs,
        scope=deps.scope,
        project_id=deps.project_id,
    )
    with pytest.raises(ConfigError):
        start_formalization("Any statement.", deps=bad_deps)


def with_lean_project(config: AppConfig, tmp_path: Path) -> AppConfig:
    project_dir = tmp_path / "lean-project"
    project_dir.mkdir(exist_ok=True)
    (project_dir / "lean-toolchain").write_text(
        config.formalization.lean_toolchain,
        encoding="utf-8",
    )
    (project_dir / "lake-manifest.json").write_text('{"packages": []}', encoding="utf-8")
    return config.model_copy(
        update={
            "formalization": config.formalization.model_copy(
                update={"lean_project_dir": project_dir}
            )
        }
    )


def generate_ready_session(env: dict[str, object], deps: FormalizationDeps) -> str:
    sessions = env["sessions"]
    assert isinstance(sessions, FormalizationSessionsRepo)
    started = start_formalization("Every finite subgroup of F* is cyclic.", deps=deps)
    confirm_interpretation(started.session_id, deps=deps)
    generated = generate_statement(started.session_id, deps=deps)
    assert generated.status is VerificationStatus.STATEMENT_GENERATED
    return started.session_id


def _closed_proof_result(
    source: str, *, success: bool, error_message: str | None = None
) -> ProofSearchResult:
    source_hash = stable_hash(source)
    compiler_attempt_id = "compile-success"
    artifact_hash = stable_hash("artifact-success")
    toolchain_id = "lean-a#manifest-a"
    proof_audit = ProofAuditResult(
        status=ProofAuditStatus.COMPLETE,
        envelopes=[
            ProofAuditEnvelope(
                audit_attempt_id="audit-success",
                compiler_attempt_id=compiler_attempt_id,
                target_declaration="finite_subgroup_cyclic",
                submitted_source_hash=source_hash,
                compiled_source_hash=source_hash,
                compiled_artifact_hash=artifact_hash,
                toolchain_id=toolchain_id,
                transitive_axioms=[],
            ).model_dump(mode="json")
        ],
    )
    step = ProofSearchStep(
        step_index=1,
        tactic_code="trivial",
        full_code=source,
        exit_code=0,
        unsolved_goals=0,
        transitive_axioms=[],
        stdout="",
        stderr="",
        duration_ms=1,
        target_declaration_exists=True,
        compiled_source_hash=source_hash,
        compiler_attempt_id=compiler_attempt_id,
        audit_attempt_id="audit-success",
        compiled_artifact_hash=artifact_hash,
        proof_audit=proof_audit,
    )
    evidence = VerificationEvidence(
        compiler_exit_code=0,
        target_declaration_exists=True,
        unsolved_goals=0,
        axiom_allowlist=["propext", "Classical.choice", "Quot.sound"],
        compiled_source_hash=source_hash,
        submitted_source_hash=source_hash,
        target_declaration="finite_subgroup_cyclic",
        toolchain_id=toolchain_id,
        compiler_attempt_id=compiler_attempt_id,
        audit_attempt_id="audit-success",
        compiled_artifact_hash=artifact_hash,
        proof_audit=proof_audit,
    )
    return ProofSearchResult(
        success=success,
        final_code=source,
        steps=[step],
        verification_evidence=evidence if success else None,
        error_message=error_message,
    )


def test_proof_search_retry_replaces_attempt_metadata_and_scopes_toolchain(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION, VALID_STATEMENT])
    deps = env["deps_for"]()
    session_id = generate_ready_session(env, deps)
    source = "theorem finite_subgroup_cyclic (G : Type*) [Group G] : True := by trivial"

    persisted, first_job_id, error = persist_proof_search_result(
        session_id,
        deps=deps,
        toolchain_id="lean-a#manifest-a",
        result=_closed_proof_result(source, success=True),
    )
    assert persisted is True
    assert error is None
    assert first_job_id is not None
    run = env["compiler_runs"].list_for_session(session_id)[-1]
    assert run["audit_status"] == "complete"
    assert run["audit_format_version"] == "proof-audit-v1"
    assert run["compiler_attempt_id"] == "compile-success"
    assert run["audit_attempt_id"] == "audit-success"
    assert run["audit_target_declaration"] == "finite_subgroup_cyclic"
    assert run["audit_submitted_source_hash"] == stable_hash(source)
    assert run["audit_compiled_artifact_hash"] == stable_hash("artifact-success")
    assert run["audit_toolchain_id"] == "lean-a#manifest-a"

    persisted, retry_job_id, error = persist_proof_search_result(
        session_id,
        deps=deps,
        toolchain_id="lean-a#manifest-a",
        result=_closed_proof_result(source, success=False, error_message="retry failed"),
    )
    assert persisted is False
    assert retry_job_id == first_job_id
    assert error == "retry failed"
    jobs = env["jobs"]
    assert isinstance(jobs, JobsRepo)
    metadata = json.loads(jobs.get(retry_job_id)["metadata_json"])
    assert metadata["search_success"] is False
    assert metadata["search_error"] == "retry failed"
    assert "goals_closed" not in metadata
    assert "verification_evidence" not in metadata
    assert "final_code_hash" not in metadata

    _, other_toolchain_job_id, _ = persist_proof_search_result(
        session_id,
        deps=deps,
        toolchain_id="lean-b#manifest-b",
        result=_closed_proof_result(source, success=False, error_message="other toolchain"),
    )
    assert other_toolchain_job_id != first_job_id


@pytest.mark.security_regression
def test_proof_persistence_rejects_audit_from_different_compiler_step(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION, VALID_STATEMENT])
    deps = env["deps_for"]()
    session_id = generate_ready_session(env, deps)
    sessions = env["sessions"]
    assert isinstance(sessions, FormalizationSessionsRepo)
    before = sessions.get(session_id)["generated_statement_json"]
    source = "theorem finite_subgroup_cyclic (G : Type*) [Group G] : True := by trivial"
    result = _closed_proof_result(source, success=True)
    mismatched_step = replace(result.steps[0], compiler_attempt_id="different-compile")
    result = replace(result, steps=[mismatched_step])

    persisted, job_id, error = persist_proof_search_result(
        session_id,
        deps=deps,
        toolchain_id="lean-a#manifest-a",
        result=result,
    )

    assert persisted is False
    assert job_id is not None
    assert "no compiler step matches" in (error or "")
    assert sessions.get(session_id)["generated_statement_json"] == before
    metadata = json.loads(env["jobs"].get(job_id)["metadata_json"])
    assert metadata["goals_closed"] is False


@pytest.mark.security_regression
def test_proof_persistence_rejects_duplicate_matching_attempts(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION, VALID_STATEMENT])
    deps = env["deps_for"]()
    session_id = generate_ready_session(env, deps)
    sessions = env["sessions"]
    assert isinstance(sessions, FormalizationSessionsRepo)
    before = sessions.get(session_id)["generated_statement_json"]
    source = "theorem finite_subgroup_cyclic (G : Type*) [Group G] : True := by trivial"
    result = _closed_proof_result(source, success=True)
    duplicate = replace(result.steps[0], step_index=2)
    result = replace(result, steps=[result.steps[0], duplicate])

    persisted, job_id, error = persist_proof_search_result(
        session_id,
        deps=deps,
        toolchain_id="lean-a#manifest-a",
        result=result,
    )

    assert persisted is False
    assert job_id is not None
    assert "multiple compiler steps match" in (error or "")
    assert sessions.get(session_id)["generated_statement_json"] == before
    metadata = json.loads(env["jobs"].get(job_id)["metadata_json"])
    assert metadata["goals_closed"] is False


class RefusingCompiler:
    def compile(self, request: CompileRequest) -> CompileResult:
        del request
        raise LeanToolchainError("pinned toolchain is unavailable")


class HashMismatchCompiler:
    def compile(self, request: CompileRequest) -> CompileResult:
        result = FakeLeanCompiler().compile(request)
        return result.model_copy(update={"compiled_source_hash": "wrong-hash"})


def test_elaborate_statement_persists_evidence_and_transitions(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION, VALID_STATEMENT])
    config = with_lean_project(env["config"], tmp_path)
    deps = env["deps_for"](config)
    session_id = generate_ready_session(env, deps)
    compiler = FakeLeanCompiler(stdout="compiled", duration_ms=17)

    step = elaborate_statement(session_id, deps=deps, compiler=compiler)

    assert step.status is VerificationStatus.STATEMENT_ELABORATED
    assert step.generated_statement is not None
    assert env["provider"].calls == 2
    assert len(compiler.requests) == 1
    request = compiler.requests[0]
    assert request.timeout_s == config.formalization.elab_timeout_s
    assert request.memory_cap_gb == config.formalization.memory_cap_gb

    session = env["sessions"].get(session_id)
    assert session["status"] == "STATEMENT_ELABORATED"
    assert session["toolchain_id"] == request.toolchain_id
    runs = env["compiler_runs"].list_for_session(session_id)
    assert len(runs) == 1
    run = runs[0]
    expected_hash = stable_hash(step.generated_statement.lean_source)
    assert run["submitted_source_hash"] == expected_hash
    assert run["compiled_source_hash"] == expected_hash
    assert run["toolchain_id"] == request.toolchain_id
    assert json.loads(run["transitive_axioms_json"]) == ["sorryAx"]
    assert run["duration_ms"] == 17

    job = env["jobs"].get(step.job_id)
    assert job["status"] == "succeeded"
    metadata = json.loads(job["metadata_json"])
    assert metadata["formalization_step"] == "elaboration"
    assert metadata["provider_call_skipped"] is True
    assert metadata["compiler_run_id"] == run["id"]


def test_elaboration_failure_is_persisted_before_session_fails(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION, VALID_STATEMENT])
    config = with_lean_project(env["config"], tmp_path)
    deps = env["deps_for"](config)
    session_id = generate_ready_session(env, deps)
    compiler = FakeLeanCompiler(
        exit_code=1,
        target_declaration_exists=False,
        stderr="type mismatch",
    )

    step = elaborate_statement(session_id, deps=deps, compiler=compiler)

    assert step.status is VerificationStatus.FAILED
    assert step.error_code == "StatementElaborationFailed"
    assert "compiler_exit_code == 1" in (step.error_message or "")
    runs = env["compiler_runs"].list_for_session(session_id)
    assert len(runs) == 1
    assert runs[0]["exit_code"] == 1
    assert runs[0]["stderr"] == "type mismatch"
    session = env["sessions"].get(session_id)
    assert session["status"] == "FAILED"
    assert session["toolchain_id"] == compiler.requests[0].toolchain_id
    assert env["jobs"].get(step.job_id)["status"] == "failed"


def test_elaboration_timeout_fails_closed_with_persisted_run(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION, VALID_STATEMENT])
    config = with_lean_project(env["config"], tmp_path)
    deps = env["deps_for"](config)
    session_id = generate_ready_session(env, deps)

    step = elaborate_statement(
        session_id,
        deps=deps,
        compiler=FakeLeanCompiler(exit_code=-9, timed_out=True, target_declaration_exists=False),
    )

    assert step.status is VerificationStatus.FAILED
    assert "compilation timed out" in (step.error_message or "")
    run = env["compiler_runs"].list_for_session(session_id)[0]
    assert run["timed_out"] == 1
    assert run["exit_code"] == -9


def test_elaboration_rejects_compiled_source_hash_mismatch(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION, VALID_STATEMENT])
    config = with_lean_project(env["config"], tmp_path)
    deps = env["deps_for"](config)
    session_id = generate_ready_session(env, deps)

    step = elaborate_statement(session_id, deps=deps, compiler=HashMismatchCompiler())

    assert step.status is VerificationStatus.FAILED
    assert "compiled_source_hash != submitted_source_hash" in (step.error_message or "")
    run = env["compiler_runs"].list_for_session(session_id)[0]
    assert run["submitted_source_hash"] != run["compiled_source_hash"]


def test_elaboration_records_toolchain_refusal_without_compiler_run(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION, VALID_STATEMENT])
    config = with_lean_project(env["config"], tmp_path)
    deps = env["deps_for"](config)
    session_id = generate_ready_session(env, deps)

    step = elaborate_statement(session_id, deps=deps, compiler=RefusingCompiler())

    assert step.status is VerificationStatus.FAILED
    assert step.error_code == "LeanToolchainError"
    assert env["compiler_runs"].list_for_session(session_id) == []
    assert env["jobs"].get(step.job_id)["status"] == "failed"
    session = env["sessions"].get(session_id)
    assert session["toolchain_id"] is not None


def test_elaboration_without_project_configuration_fails_before_compile(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION, VALID_STATEMENT])
    deps = env["deps_for"]()
    session_id = generate_ready_session(env, deps)
    compiler = FakeLeanCompiler()

    step = elaborate_statement(session_id, deps=deps, compiler=compiler)

    assert step.status is VerificationStatus.FAILED
    assert step.error_code == "LeanProjectNotConfigured"
    assert step.job_id is None
    assert compiler.requests == []
    assert env["compiler_runs"].list_for_session(session_id) == []


def test_elaboration_requires_generated_statement(tmp_path: Path) -> None:
    env = formalization_env(tmp_path, [VALID_INTERPRETATION])
    config = with_lean_project(env["config"], tmp_path)
    deps = env["deps_for"](config)
    started = start_formalization("Every finite subgroup of F* is cyclic.", deps=deps)

    with pytest.raises(FormalizationError, match="STATEMENT_GENERATED"):
        elaborate_statement(started.session_id, deps=deps, compiler=FakeLeanCompiler())
