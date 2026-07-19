from __future__ import annotations

from pathlib import Path

from paper_rag.config import AppConfig
from paper_rag.db import (
    Database,
    JobsRepo,
    ProviderCallsRepo,
    SocraticSessionsRepo,
    SocraticTurnsRepo,
    ensure_bootstrap,
)
from paper_rag.socratic import render_socratic_report


def telemetry_env(tmp_path: Path):  # type: ignore[no-untyped-def]
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
providers:
  fake: {type: openai-compatible, base_url: http://example.invalid, requires_api_key: false}
models:
  fake/model: {provider: fake, retention_class: local-only}
tasks:
  proof_guidance: {models: [fake/model]}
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
        SocraticSessionsRepo(connection),
        SocraticTurnsRepo(connection),
        JobsRepo(connection),
        ProviderCallsRepo(connection),
    )


def add_turn(
    *,
    session_id: str,
    level: int,
    sessions: SocraticSessionsRepo,
    turns: SocraticTurnsRepo,
    jobs: JobsRepo,
    calls: ProviderCallsRepo,
    project_id: str,
    grounded: bool = True,
    refusal: bool = False,
    guard_passed: bool = True,
    cost: float | None = 0.1,
) -> None:
    del sessions
    job_id, _ = jobs.get_or_create(
        project_id=project_id,
        task_name="proof_guidance",
        idempotency_key=f"{session_id}:{level}",
        requested_model_id=None if refusal else "fake/model",
        prompt_version=f"hint_v1_n{level}",
        config_hash="config",
        input_content_hash=f"input:{session_id}:{level}",
        metadata={
            "socratic_session_id": session_id,
            "grounded": grounded,
            **({"socratic_refusal": "ungrounded_higher_level"} if refusal else {}),
        },
    )
    jobs.finish(job_id, status="succeeded")
    turns.add(
        session_id=session_id,
        level=level,
        hint_text="refused" if refusal else f"hint N{level}",
        job_id=job_id,
        guard_passed=guard_passed,
        guard_violations=(
            []
            if guard_passed
            else [{"check": "technique_name", "level": level, "detail": "fixture"}]
        ),
        retrieval_context_ids=[] if not grounded else ["pu-1"],
    )
    if not refusal:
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


def test_socratic_report_renders_known_unlock_guard_refusal_and_cost_metrics(
    tmp_path: Path,
) -> None:
    _, ids, sessions, turns, jobs, calls = telemetry_env(tmp_path)
    project_id = ids["project_id"]

    n2 = sessions.create(
        project_id=project_id,
        statement="s1",
        user_progress="p1",
        collection="alpha",
        session_id="session-n2",
    )
    add_turn(
        session_id=n2,
        level=1,
        sessions=sessions,
        turns=turns,
        jobs=jobs,
        calls=calls,
        project_id=project_id,
        cost=0.1,
    )
    add_turn(
        session_id=n2,
        level=2,
        sessions=sessions,
        turns=turns,
        jobs=jobs,
        calls=calls,
        project_id=project_id,
        cost=0.2,
    )
    sessions.mark_unblocked(n2, 2)

    overshot = sessions.create(
        project_id=project_id,
        statement="s2",
        user_progress="p2",
        collection="alpha",
        session_id="session-overshot",
    )
    for level in (1, 2):
        add_turn(
            session_id=overshot,
            level=level,
            sessions=sessions,
            turns=turns,
            jobs=jobs,
            calls=calls,
            project_id=project_id,
            cost=0.05,
        )
    sessions.mark_unblocked(overshot, 1)

    refused = sessions.create(
        project_id=project_id,
        statement="s3",
        user_progress="p3",
        collection="beta",
        session_id="session-refused",
    )
    add_turn(
        session_id=refused,
        level=1,
        sessions=sessions,
        turns=turns,
        jobs=jobs,
        calls=calls,
        project_id=project_id,
        grounded=False,
        cost=0.03,
    )
    add_turn(
        session_id=refused,
        level=2,
        sessions=sessions,
        turns=turns,
        jobs=jobs,
        calls=calls,
        project_id=project_id,
        grounded=False,
        refusal=True,
    )

    violated = sessions.create(
        project_id=project_id,
        statement="s4",
        user_progress="p4",
        collection="beta",
        session_id="session-violated",
    )
    add_turn(
        session_id=violated,
        level=1,
        sessions=sessions,
        turns=turns,
        jobs=jobs,
        calls=calls,
        project_id=project_id,
        guard_passed=False,
        cost=None,
    )

    report = render_socratic_report(sessions=sessions, turns=turns, calls=calls)

    assert "- Sessions: 4" in report
    assert "- Sessions unblocked: 2" in report
    assert "- Median unlock level: N1.5" in report
    assert "Spoiler overshoot (levels served beyond unlock): 1" in report
    assert "Sessions abstained/refused: 1" in report
    assert "| N1 | 1 | 4 | 25.0% |" in report
    assert "| N2 | 0 | 2 | 0.0% |" in report
    assert "| N1 | 1 |" in report and "| N2 | 1 |" in report
    assert "| alpha | 2 | 2 | 0 |" in report
    assert "| beta | 2 | 0 | 1 |" in report
    assert "| session-n2 | alpha | unblocked | $0.300000 |" in report
    assert "| session-violated | beta | active | unknown |" in report
    assert "Small-n warning: fewer than 20 sessions" in report
