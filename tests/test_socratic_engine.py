from __future__ import annotations

import json
from pathlib import Path

import pytest

from paper_rag.collection_scope import CollectionScope, resolve_collection_scope
from paper_rag.config import PARSER_VERSION, AppConfig
from paper_rag.db import (
    Database,
    JobsRepo,
    ProofUnitsRepo,
    ProviderCallsRepo,
    SocraticSessionsRepo,
    SocraticTurnsRepo,
    SourceDocumentsRepo,
    TechniqueCardsRepo,
    ensure_bootstrap,
)
from paper_rag.errors import SocraticError
from paper_rag.policy import PolicyEngine
from paper_rag.providers import (
    GenerationRequest,
    GenerationResult,
    ProviderRegistry,
    RetryPolicy,
)
from paper_rag.retrieval import FusionDeps, SignalHit
from paper_rag.socratic import (
    HINT_PROMPT_VERSION,
    SocraticDeps,
    list_hint_turns,
    mark_unblocked,
    render_socratic_report,
    request_hint,
    start_session,
)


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


class ProofSignal:
    def __init__(self, name: str, unit_id: str, *, empty: bool = False) -> None:
        self.name = name
        self.unit_id = unit_id
        self.empty = empty
        self.queries: list[str] = []

    def retrieve(self, query: str, top_k: int, *, scope: CollectionScope) -> list[SignalHit]:
        del scope
        self.queries.append(query)
        if self.empty:
            return []
        return [
            SignalHit(
                signal=self.name,  # type: ignore[arg-type]
                rank=1,
                score=1.0,
                paper_id="paper-1",
                proof_id=self.unit_id,
                text="A finite-structure statement.",
                start_index=0,
                parser_version=PARSER_VERSION,
            )
        ][:top_k]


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
  proof_guidance: {{models: [fake/model], max_cost_per_request_usd: 0.30}}
retrieval:
  top_k: 3
  mode: fusion
  fusion: {{k: 60, signals: [statement, technique, lexical]}}
  gate: {{min_fused_score: 0.0, min_signals: 1, enabled: true}}
socratic:
  max_cost_per_session_usd: {cap}
""",
        encoding="utf-8",
    )
    return AppConfig.load(path, env={})


def socratic_env(
    tmp_path: Path,
    outputs: list[str],
    *,
    grounded: bool = True,
    cap: float = 1.0,
):  # type: ignore[no-untyped-def]
    config = make_config(tmp_path, cap=cap)
    database = Database(tmp_path / "socratic.sqlite3")
    database.migrate()
    connection = database.connect()
    ids = ensure_bootstrap(connection, config)
    jobs = JobsRepo(connection)
    calls = ProviderCallsRepo(connection)
    units = ProofUnitsRepo(connection)
    cards = TechniqueCardsRepo(connection)
    sessions = SocraticSessionsRepo(connection)
    turns = SocraticTurnsRepo(connection)
    document_id = SourceDocumentsRepo(connection).upsert(
        collection_id=ids["default_collection_id"],
        external_id="paper-1",
        title="Finite Structures",
        content_hash="c" * 64,
    )
    scope = resolve_collection_scope(
        connection, project_id=ids["project_id"], collection_name="default"
    )
    segment_job, _ = jobs.get_or_create(
        project_id=ids["project_id"],
        task_name="segmentation",
        idempotency_key="segment:paper-1",
        requested_model_id="fake/model",
        prompt_version="seg_v1",
        config_hash=config.config_hash,
        input_content_hash="c" * 64,
    )
    unit_id = "pu-socratic-fixture"
    units.add_proposed(
        unit_id=unit_id,
        source_document_id=document_id,
        paper_id="paper-1",
        statement_text="Every object in the family has a finite invariant.",
        proof_text=(
            "Take the least counterexample and restrict to a smaller object before applying "
            "the inductive hypothesis to the remaining finite structure."
        ),
        char_start=0,
        char_end=180,
        statement_char_start=0,
        statement_char_end=55,
        proof_char_start=56,
        proof_char_end=180,
        statement_kind="theorem",
        parser_version=PARSER_VERSION,
        job_id=segment_job,
    )
    units.set_review(unit_id, status="validated", review_metadata={"reviewer": "owner"})
    cards.add(
        card_id="tc-socratic-fixture",
        proof_unit_id=unit_id,
        job_id=segment_job,
        techniques=["induction"],
        summary="Reduce to a smaller finite object.",
        evidence_quotes=["least counterexample"],
        taxonomy_version="open-v0",
    )
    signals = {
        name: ProofSignal(name, unit_id, empty=not grounded)
        for name in ("statement", "technique", "lexical")
    }
    fusion = FusionDeps(config=config.retrieval, signals=signals, proof_units=units)
    provider = QueueProvider(outputs)
    factory_calls = {"count": 0}

    def deps_for(selected_config: AppConfig = config) -> SocraticDeps:
        def provider_factory() -> ProviderRegistry:
            factory_calls["count"] += 1
            return ProviderRegistry(
                selected_config,
                jobs,
                calls,
                {"fake": provider},
                project_id=ids["project_id"],
                prompt_version=HINT_PROMPT_VERSION,
                retry=RetryPolicy(max_attempts=1),
            )

        return SocraticDeps(
            config=selected_config,
            engine=PolicyEngine(selected_config),
            provider_factory=provider_factory,
            fusion=fusion,
            jobs=jobs,
            sessions=sessions,
            turns=turns,
            proof_units=units,
            cards=cards,
            scope=scope,
            connection=connection,
            project_id=ids["project_id"],
        )

    return {
        "config": config,
        "database": database,
        "jobs": jobs,
        "calls": calls,
        "sessions": sessions,
        "turns": turns,
        "signals": signals,
        "provider": provider,
        "factory_calls": factory_calls,
        "deps_for": deps_for,
    }


def test_session_freezes_fusion_context_and_enforces_strict_escalation(tmp_path: Path) -> None:
    env = socratic_env(
        tmp_path,
        [
            "Which invariant controls the finite structure?",
            "Use induction; compare with Finite Structures, statement pu-socratic-fixture.",
        ],
    )
    deps = env["deps_for"]()

    started = start_session(
        "Prove the finite structure theorem.",
        "I found a minimal object.",
        deps=deps,
    )
    assert started.grounded and not started.gate.abstain
    assert started.first_turn is not None and started.first_turn.level == 1
    assert started.first_turn.hint_text is not None
    assert env["jobs"].get(started.first_turn.job_id)["prompt_version"] == "hint_v1_n1"
    assert env["provider"].calls == 1
    assert all(len(signal.queries) == 1 for signal in env["signals"].values())

    with pytest.raises(SocraticError, match="strict escalation"):
        request_hint(started.session_id, deps=deps, level=3)
    second = request_hint(started.session_id, deps=deps)
    assert second.level == 2 and second.hint_text is not None
    assert env["jobs"].get(second.job_id)["prompt_version"] == "hint_v1_n2"
    assert env["provider"].calls == 2
    assert all(len(signal.queries) == 1 for signal in env["signals"].values())
    assert request_hint(started.session_id, deps=deps, level=2).turn_id == second.turn_id
    assert env["provider"].calls == 2

    mark_unblocked(started.session_id, 2, deps=deps, note="The analogy supplied the invariant.")
    session = env["sessions"].get(started.session_id)
    assert session["status"] == "unblocked" and session["unlock_level"] == 2
    with pytest.raises(SocraticError, match="cannot serve hints"):
        request_hint(started.session_id, deps=deps)


def test_guard_violation_is_withheld_persisted_and_manually_retryable(tmp_path: Path) -> None:
    leaked = "Use induction immediately."
    clean = "Which invariant decreases when you pass to a smaller object?"
    env = socratic_env(tmp_path, [leaked, clean])
    deps = env["deps_for"]()

    started = start_session("Prove the claim.", "I am stuck.", deps=deps)
    first = started.first_turn
    assert first is not None and first.hint_text is None
    assert first.refusal is not None and "technique_name" in first.refusal
    row = env["turns"].get(first.turn_id)
    assert row["hint_text"] == leaked
    assert not row["guard_passed"]
    assert env["jobs"].get(first.job_id)["status"] == "succeeded"
    safe_history = list_hint_turns(
        started.session_id,
        sessions=env["sessions"],
        turns=env["turns"],
        jobs=env["jobs"],
    )
    assert safe_history[0].hint_text is None
    assert safe_history[0].refusal is not None and leaked not in safe_history[0].refusal

    changed_config = env["config"].model_copy(
        update={
            "socratic": env["config"].socratic.model_copy(update={"max_cost_per_session_usd": 2.0})
        }
    )
    retried = request_hint(started.session_id, deps=env["deps_for"](changed_config))
    assert retried.level == 1 and retried.hint_text == clean
    assert retried.turn_id == first.turn_id
    assert retried.job_id != first.job_id
    assert env["provider"].calls == 2
    job_metadata = json.loads(env["jobs"].get(retried.job_id)["metadata_json"])
    assert len(job_metadata["guard_attempts"]) == 2
    assert [attempt["passed"] for attempt in job_metadata["guard_attempts"]] == [False, True]
    assert job_metadata["socratic_session_job_ids"] == [first.job_id, retried.job_id]
    telemetry = render_socratic_report(
        sessions=env["sessions"],
        turns=env["turns"],
        calls=env["calls"],
    )
    assert "| N1 | 1 | 2 | 50.0% |" in telemetry
    assert f"| {started.session_id} | default | active | $0.000600 |" in telemetry


def test_gate_abstain_refuses_every_level_without_provider(tmp_path: Path) -> None:
    provider_hint = "What broad area does the goal suggest?"
    env = socratic_env(tmp_path, [provider_hint], grounded=False)
    deps = env["deps_for"]()

    started = start_session("Prove an unknown claim.", "No progress.", deps=deps)
    assert not started.grounded and started.gate.abstain
    assert started.first_turn is not None and started.first_turn.hint_text is None
    assert "require authorized analogous corpus material" in started.first_turn.refusal
    factory_count = env["factory_calls"]["count"]
    provider_calls = env["provider"].calls

    refused = request_hint(started.session_id, deps=deps)
    assert refused.level == 1 and refused.hint_text is None
    assert "require authorized analogous corpus material" in refused.refusal
    assert env["factory_calls"]["count"] == factory_count
    assert env["provider"].calls == provider_calls
    assert env["calls"].list_for_job(refused.job_id) == []
    metadata = json.loads(env["jobs"].get(refused.job_id)["metadata_json"])
    assert metadata["provider_call_skipped"] is True


def test_session_cost_cap_pauses_before_call_and_resumes_after_override(tmp_path: Path) -> None:
    env = socratic_env(
        tmp_path,
        ["Which invariant controls the finite structure?"],
        cap=0.000001,
    )
    low_deps = env["deps_for"]()

    started = start_session("Prove the claim.", "I am stuck.", deps=low_deps)
    assert started.first_turn is not None and started.first_turn.refusal is not None
    assert started.first_turn.turn_id is None
    assert env["provider"].calls == 0
    assert env["sessions"].get(started.session_id)["status"] == "paused"
    assert env["turns"].list_for_session(started.session_id) == []

    raised = env["config"].model_copy(
        update={
            "socratic": env["config"].socratic.model_copy(update={"max_cost_per_session_usd": 1.0})
        }
    )
    resumed = request_hint(started.session_id, deps=env["deps_for"](raised))
    assert resumed.level == 1 and resumed.hint_text is not None
    assert env["provider"].calls == 1
    assert env["sessions"].get(started.session_id)["status"] == "active"


def test_job_metadata_contains_hashes_and_ids_not_user_content(tmp_path: Path) -> None:
    statement = "Sensitive local theorem statement"
    progress = "Sensitive private partial proof"
    env = socratic_env(tmp_path, ["Which invariant should you inspect first?"])
    started = start_session(statement, progress, deps=env["deps_for"]())

    assert started.first_turn is not None
    metadata = env["jobs"].get(started.first_turn.job_id)["metadata_json"]
    assert statement not in metadata and progress not in metadata
    parsed = json.loads(metadata)
    assert parsed["statement_progress_hash"]
    assert parsed["retrieval_context_ids"] == started.first_turn.context_ids
