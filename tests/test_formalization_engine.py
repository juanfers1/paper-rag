from __future__ import annotations

import json
from pathlib import Path

import pytest

from paper_rag.config import AppConfig
from paper_rag.db import (
    CompilerRunsRepo,
    Database,
    FormalizationSessionsRepo,
    JobsRepo,
    ProviderCallsRepo,
    ensure_bootstrap,
)
from paper_rag.domain.verification import VerificationStatus
from paper_rag.errors import ConfigError, FormalizationError
from paper_rag.formalization import (
    FormalizationDeps,
    NormalizedInterpretation,
    confirm_interpretation,
    generate_statement,
    start_formalization,
)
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
        project_id=deps.project_id,
    )
    with pytest.raises(ConfigError):
        start_formalization("Any statement.", deps=bad_deps)
