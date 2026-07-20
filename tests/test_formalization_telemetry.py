from __future__ import annotations

from pathlib import Path

from paper_rag.config import AppConfig
from paper_rag.db import (
    CompilerRunsRepo,
    Database,
    FormalizationSessionsRepo,
    JobsRepo,
    ProviderCallsRepo,
    ensure_bootstrap,
)
from paper_rag.formalization import render_formalization_report


def telemetry_env(tmp_path: Path):  # type: ignore[no-untyped-def]
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
providers:
  fake: {type: openai-compatible, base_url: http://example.invalid, requires_api_key: false}
models:
  fake/model: {provider: fake, retention_class: local-only}
tasks:
  formalization: {models: [fake/model], require_tool_execution: false}
""",
        encoding="utf-8",
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "telemetry.sqlite3")
    database.migrate()
    connection = database.connect()
    ids = ensure_bootstrap(connection, config)
    return (
        config,
        ids,
        FormalizationSessionsRepo(connection),
        CompilerRunsRepo(connection),
        JobsRepo(connection),
        ProviderCallsRepo(connection),
    )


def add_job(
    *,
    session_id: str,
    step: str,
    project_id: str,
    config: AppConfig,
    jobs: JobsRepo,
    calls: ProviderCallsRepo,
    cost: float | None = 0.0,
    provider_call: bool = False,
) -> str:
    job_id, _ = jobs.get_or_create(
        project_id=project_id,
        task_name="formalization",
        idempotency_key=f"{session_id}:{step}",
        requested_model_id="fake/model" if provider_call else None,
        prompt_version=f"{step}_v1",
        config_hash=config.config_hash,
        input_content_hash=f"input:{session_id}:{step}",
        metadata={
            "formalization_session_id": session_id,
            "formalization_step": step,
            "provider_call_skipped": not provider_call,
        },
    )
    jobs.finish(job_id, status="succeeded")
    if provider_call:
        calls.insert(
            job_id=job_id,
            provider_name="fake",
            protocol="openai-compatible",
            requested_model_id="fake/model",
            effective_model_id="fake/model",
            status="ok",
            input_tokens=10,
            output_tokens=10,
            estimated_cost_usd=cost,
            pricing_snapshot=None,
            latency_ms=1,
            fallback_used=False,
        )
    return job_id


def test_formalization_report_renders_outcomes_attempt_rate_evidence_and_cost(
    tmp_path: Path,
) -> None:
    config, ids, sessions, runs, jobs, calls = telemetry_env(tmp_path)
    project_id = ids["project_id"]

    success = sessions.create(
        project_id=project_id,
        statement_text="A statement that elaborates.",
        collection="private",
        session_id="session-success",
    )
    add_job(
        session_id=success,
        step="interpretation",
        project_id=project_id,
        config=config,
        jobs=jobs,
        calls=calls,
        cost=0.25,
        provider_call=True,
    )
    success_elaboration_job = add_job(
        session_id=success,
        step="elaboration",
        project_id=project_id,
        config=config,
        jobs=jobs,
        calls=calls,
    )
    sessions.set_elaborated(success, toolchain_id="lean#manifest")
    runs.insert(
        session_id=success,
        job_id=success_elaboration_job,
        toolchain_id="lean#manifest",
        submitted_source_hash="same",
        compiled_source_hash="same",
        exit_code=0,
        timed_out=False,
        target_declaration_exists=True,
        unsolved_goals=0,
        transitive_axioms=["sorryAx"],
        stdout="",
        stderr="",
        duration_ms=12,
    )

    failed = sessions.create(
        project_id=project_id,
        statement_text="A statement refused by the toolchain.",
        session_id="session-failed",
    )
    failed_job = add_job(
        session_id=failed,
        step="elaboration",
        project_id=project_id,
        config=config,
        jobs=jobs,
        calls=calls,
    )
    jobs.finish(
        failed_job,
        status="failed",
        error_code="LeanToolchainError",
        error_message="toolchain absent",
    )
    sessions.set_failed(
        failed,
        error_code="LeanToolchainError",
        error_message="toolchain absent",
    )

    proposed = sessions.create(
        project_id=project_id,
        statement_text="A statement awaiting confirmation.",
        session_id="session-proposed",
    )
    sessions.set_interpretation(
        proposed,
        status="INTERPRETATION_PROPOSED",
        interpretation_json="{}",
    )
    add_job(
        session_id=proposed,
        step="interpretation",
        project_id=project_id,
        config=config,
        jobs=jobs,
        calls=calls,
        cost=None,
        provider_call=True,
    )

    report = render_formalization_report(sessions=sessions, jobs=jobs, compiler_runs=runs)

    assert "- Sessions: 3" in report
    assert "- Elaboration attempts: 2" in report
    assert "- Successful elaborations: 1" in report
    assert "- Elaboration success rate: 1/2 (50.0%)" in report
    assert "- Persisted compiler evidence rows: 1" in report
    assert "| INTERPRETATION_PROPOSED | 1 |" in report
    assert "| STATEMENT_ELABORATED | 1 |" in report
    assert "| FAILED | 1 |" in report
    assert "| LeanToolchainError | 1 |" in report
    assert "| session-success | private | STATEMENT_ELABORATED | $0.250000 |" in report
    assert "| session-failed | default | FAILED | $0.000000 |" in report
    assert "| session-proposed | default | INTERPRETATION_PROPOSED | unknown |" in report
    assert "Small-n warning: fewer than 20 sessions" in report


def test_formalization_report_handles_no_sessions(tmp_path: Path) -> None:
    _, _, sessions, runs, jobs, _ = telemetry_env(tmp_path)

    report = render_formalization_report(sessions=sessions, jobs=jobs, compiler_runs=runs)

    assert "- Sessions: 0" in report
    assert "- Elaboration success rate: 0/0 (n/a)" in report
    assert "| (none) | 0 |" in report
