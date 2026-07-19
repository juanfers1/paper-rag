from __future__ import annotations

import json
import re
import shutil
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

import paper_rag.cli as cli
from paper_rag.core import DeterministicHashEmbedder
from paper_rag.db import JobsRepo, ProviderCallsRepo
from paper_rag.providers import (
    GenerationRequest,
    GenerationResult,
    ProviderRegistry,
)
from paper_rag.providers.retry import RetryPolicy

FIXTURES = Path(__file__).parent / "fixtures"
runner = CliRunner()


class CLIProvider:
    def generate(
        self,
        model_id: str,
        request: GenerationRequest,
    ) -> GenerationResult:
        if request.task == "segmentation":
            text = request.messages[0].content.removeprefix("Document:\n")
            statement_end = min(40, len(text) - 2)
            output = json.dumps(
                {
                    "proposals": [
                        {
                            "statement_span": [0, statement_end],
                            "proof_span": [statement_end + 1, len(text)],
                            "statement_kind": "other",
                        }
                    ]
                }
            )
        elif request.task == "technique_cards":
            proof = request.messages[0].content.split("\n\nProof:\n", 1)[1]
            output = json.dumps(
                {
                    "techniques": ["fixture-technique"],
                    "summary": "Fixture technique card.",
                    "evidence_quotes": [proof],
                    "taxonomy_version": "open-v0",
                }
            )
        else:
            output = "Use the universal property [1]."
        return GenerationResult(
            text=output,
            model_id=model_id,
            requested_model_id=model_id,
            provider="local",
            input_tokens=5,
            output_tokens=5,
            stop_reason="stop",
            latency_ms=1,
            record_id=0,
            estimated_cost_usd=0.0,
        )


@pytest.fixture
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    config = tmp_path / "config.yaml"
    config.write_text(
        f"""
providers:
  local: {{type: openai-compatible, base_url: http://localhost:1/v1, requires_api_key: false}}
models:
  local/model: {{provider: local, structured_output: true, retention_class: local-only}}
tasks:
  ask: {{models: [local/model]}}
  segmentation: {{models: [local/model], require_structured_output: true, on_exhaustion: pause}}
  technique_cards: {{models: [local/model], on_exhaustion: pause}}
  evaluation: {{fallback_disabled: true}}
chunking: {{size: 220, overlap: 30}}
retrieval: {{top_k: 5, embedder: test-hash}}
paths:
  db: {tmp_path / "data.sqlite3"}
  chroma: {tmp_path / "chroma"}
  raw_pdfs: {tmp_path / "raw"}
  golden: {tmp_path / "golden"}
  reports: {tmp_path / "reports"}
"""
    )
    monkeypatch.setattr(cli, "_make_embedder", lambda _: DeterministicHashEmbedder())

    def registry(runtime: cli.Runtime, prompt_version: str = "v1") -> ProviderRegistry:
        connection = runtime.database.connect()
        return ProviderRegistry(
            runtime.config,
            JobsRepo(connection),
            ProviderCallsRepo(connection),
            {"local": CLIProvider()},
            project_id=runtime.ids["project_id"],
            prompt_version=prompt_version,
            retry=RetryPolicy(max_attempts=1),
        )

    monkeypatch.setattr(cli.Runtime, "registry", registry)
    return {"root": tmp_path, "config": config}


def invoke(config: Path, *args: str):  # type: ignore[no-untyped-def]
    return runner.invoke(cli.app, ["--config", str(config), *args])


def test_cli_core_and_foundation_commands(cli_env) -> None:  # type: ignore[no-untyped-def]
    config = cli_env["config"]
    migrated = invoke(config, "db", "migrate")
    assert migrated.exit_code == 0
    assert "0001_init" in migrated.output and "0002_eval_provenance" in migrated.output
    assert invoke(config, "config", "validate").exit_code == 0
    assert invoke(config, "providers", "validate").exit_code == 0

    added = invoke(config, "add-pdf", str(FIXTURES / "category-theory.pdf"))
    assert added.exit_code == 0 and "added_chunks=" in added.output
    listing = invoke(config, "list-papers")
    assert listing.exit_code == 0 and "Universal Properties" in listing.output
    answer = invoke(
        config,
        "ask",
        "What does Yoneda say?",
        "--top-k",
        "1",
        "--prompt-version",
        "ask-test-v2",
    )
    assert answer.exit_code == 0 and "universal property" in answer.output
    assert "record_id=" in answer.output

    directory = cli_env["root"] / "pdfs"
    directory.mkdir()
    shutil.copyfile(FIXTURES / "topology.pdf", directory / "topology.pdf")
    many = invoke(config, "add-pdfs-dir", str(directory))
    assert many.exit_code == 0 and "Indexed 1 PDF" in many.output


def test_cli_eval_baseline_and_report(cli_env) -> None:  # type: ignore[no-untyped-def]
    config = cli_env["config"]
    for name in ("category-theory.pdf", "topology.pdf", "computability.pdf"):
        assert invoke(config, "add-pdf", str(FIXTURES / name)).exit_code == 0
    imported = invoke(config, "eval", "import", str(FIXTURES / "analogies-v0.jsonl"))
    assert imported.exit_code == 0 and "inserted=3" in imported.output
    run = invoke(config, "eval", "run", "analogies-v0", "--task", "retrieval-baseline")
    assert run.exit_code == 0
    run_id = int(re.search(r"Evaluation run: (\d+)", run.output).group(1))
    report = invoke(config, "eval", "report", str(run_id))
    assert report.exit_code == 0 and "hit_at_5" in report.output


def test_cli_model_output_blind_review_flow(cli_env) -> None:  # type: ignore[no-untyped-def]
    config = cli_env["config"]
    imported = invoke(config, "eval", "import", str(FIXTURES / "hint-bench-v0.jsonl"))
    assert imported.exit_code == 0
    routing = cli_env["root"] / "routing.yaml"
    routing.write_text("models: [local/model]\n")
    run = invoke(
        config,
        "eval",
        "run",
        "hint-bench-v0",
        "--task",
        "model-output",
        "--models-config",
        str(routing),
    )
    assert run.exit_code == 0
    run_id = int(re.search(r"Evaluation run: (\d+)", run.output).group(1))
    blind = cli_env["root"] / "blind.jsonl"
    exported = invoke(
        config,
        "eval",
        "export-blind",
        str(run_id),
        "--output",
        str(blind),
    )
    assert exported.exit_code == 0 and blind.is_file()
    blind_rows = [json.loads(line) for line in blind.read_text().splitlines()]
    assert "local/model" not in blind.read_text()
    scores = cli_env["root"] / "scores.jsonl"
    scores.write_text(
        "".join(
            json.dumps(
                {
                    "review_id": row["review_id"],
                    "correctness": 2,
                    "spoiler": 0,
                    "usefulness": 2,
                    "analogy_fidelity": 2,
                    "analogy_appropriateness": 2,
                    "contract_compliance": 2,
                    "reviewer_notes": "ok",
                }
            )
            + "\n"
            for row in blind_rows
        )
    )
    imported_scores = invoke(
        config,
        "eval",
        "import-scores",
        str(run_id),
        str(scores),
    )
    assert imported_scores.exit_code == 0 and "Imported 2 score" in imported_scores.output


def test_cli_pr1_segmentation_cards_and_golden_flow(cli_env) -> None:  # type: ignore[no-untyped-def]
    config = cli_env["config"]
    for name in ("category-theory.pdf", "topology.pdf", "computability.pdf"):
        assert invoke(config, "add-pdf", str(FIXTURES / name)).exit_code == 0

    segmented = invoke(config, "segment", "run")
    assert segmented.exit_code == 0
    assert "succeeded=3" in segmented.output
    status = invoke(config, "segment", "status")
    assert status.exit_code == 0 and "proposed=3" in status.output

    review = cli_env["root"] / "segment-review.jsonl"
    exported = invoke(config, "segment", "export-review", "--output", str(review))
    assert exported.exit_code == 0 and review.is_file()
    decisions = [json.loads(line) for line in review.read_text().splitlines()]
    for decision in decisions:
        decision["verdict"] = "valid"
        decision["reviewer"] = "cli-owner"
    review.write_text("".join(json.dumps(row) + "\n" for row in decisions))
    imported = invoke(config, "segment", "import-review", str(review))
    assert imported.exit_code == 0 and "validated=3" in imported.output

    cards = invoke(config, "cards", "extract")
    assert cards.exit_code == 0 and "succeeded=3" in cards.output

    analogies_v1 = cli_env["root"] / "analogies-v1.jsonl"
    migrated = invoke(
        config,
        "golden",
        "migrate",
        str(FIXTURES / "analogies-v0.jsonl"),
        "--output",
        str(analogies_v1),
    )
    assert migrated.exit_code == 0 and "Mapped=2" in migrated.output
    assert "carried_no_match=1" in migrated.output  # ADR-023
    imported_v1 = invoke(config, "eval", "import", str(analogies_v1))
    assert imported_v1.exit_code == 0 and "inserted=3" in imported_v1.output

    lexical = invoke(config, "index", "rebuild-lexical")
    statements = invoke(config, "index", "sync-statements")
    techniques = invoke(config, "index", "sync-techniques")
    assert lexical.exit_code == 0 and "lexical:" in lexical.output
    assert statements.exit_code == 0 and "total=3" in statements.output
    assert techniques.exit_code == 0 and "total=3" in techniques.output

    baseline = invoke(config, "eval", "run", "analogies-v1", "--task", "retrieval-baseline")
    fusion = invoke(config, "eval", "run", "analogies-v1", "--task", "retrieval-fusion")
    assert baseline.exit_code == 0 and fusion.exit_code == 0
    baseline_id = int(re.search(r"Evaluation run: (\d+)", baseline.output).group(1))
    fusion_id = int(re.search(r"Evaluation run: (\d+)", fusion.output).group(1))
    comparison = invoke(config, "eval", "compare", str(baseline_id), str(fusion_id))
    assert comparison.exit_code == 0 and "Per-signal contribution" in comparison.output
    assert "Gate settings" in comparison.output
    calibration = invoke(config, "eval", "calibrate-gate", str(fusion_id))
    assert calibration.exit_code == 0 and "EXPERIMENTAL gate calibration" in calibration.output

    fused_answer = invoke(config, "ask", "What does Yoneda say?", "--mode", "fusion")
    assert fused_answer.exit_code == 0
    assert "universal property" in fused_answer.output
    assert "record_id=" in fused_answer.output


def test_cli_fusion_abstains_without_constructing_or_calling_provider(
    cli_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # type: ignore[no-untyped-def]
    def forbidden_registry(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("provider registry must stay lazy on gate abstention")

    monkeypatch.setattr(cli.Runtime, "registry", forbidden_registry)
    result = invoke(cli_env["config"], "ask", "No indexed evidence", "--mode", "fusion")
    assert result.exit_code == 0
    assert "experimental relevance gate" in result.output
    assert "abstained (no_candidates)" in result.output
    assert "provider_call=skipped" in result.output

    connection = sqlite3.connect(cli_env["root"] / "data.sqlite3")
    connection.row_factory = sqlite3.Row
    assert connection.execute("SELECT COUNT(*) FROM provider_calls").fetchone()[0] == 0
    job = connection.execute("SELECT * FROM jobs WHERE task_name='ask'").fetchone()
    assert job is not None and job["status"] == "succeeded"
    metadata = json.loads(job["metadata_json"])
    assert metadata["provider_call_skipped"] is True
    assert metadata["gate_decision"]["abstain"] is True
    connection.close()


@pytest.mark.parametrize(
    "args",
    [
        ("add-pdfs-dir", "missing"),
        ("eval", "run", "missing-v0", "--task", "retrieval-baseline"),
        ("eval", "run", "missing-v0", "--task", "retrieval-fusion"),
        ("eval", "report", "999"),
        ("eval", "calibrate-gate", "999"),
        ("eval", "compare", "1"),
        ("eval", "export-blind", "999", "--output", "blind.jsonl"),
        ("index", "rebuild-lexical", "unexpected"),
        ("index", "sync-statements", "unexpected"),
        ("index", "sync-techniques", "unexpected"),
        ("ask", "question", "--mode", "invalid"),
    ],
)
def test_cli_failure_paths_are_actionable(cli_env, args: tuple[str, ...]) -> None:  # type: ignore[no-untyped-def]
    result = invoke(cli_env["config"], *args)
    assert result.exit_code != 0
    assert "Error" in result.output or "does not exist" in result.output


def test_reserved_future_commands_are_not_registered() -> None:
    help_result = runner.invoke(cli.app, ["--help"])
    assert help_result.exit_code == 0
    for command in ("find-gaps", "find-analogies", "extract-concepts", "add-arxiv"):
        assert command not in help_result.output
