from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

import paper_rag.cli as cli
from paper_rag.core import DeterministicHashEmbedder
from paper_rag.providers import GenerationRequest, GenerationResult

FIXTURES = Path(__file__).parent / "fixtures"
runner = CliRunner()


class CLIRegistry:
    def generate(
        self,
        model_id: str,
        request: GenerationRequest,
        *,
        fallback_used: bool = False,
    ) -> GenerationResult:
        return GenerationResult(
            text="Use the universal property [1].",
            model_id=model_id,
            requested_model_id=model_id,
            provider="local",
            input_tokens=5,
            output_tokens=5,
            stop_reason="stop",
            latency_ms=1,
            record_id=99,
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
  local/model: {{provider: local, retention_class: local-only}}
tasks:
  ask: {{models: [local/model]}}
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
    monkeypatch.setattr(
        cli.Runtime,
        "registry",
        lambda self, prompt_version="v1": CLIRegistry(),
    )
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
    assert "record_id=99" in answer.output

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


@pytest.mark.parametrize(
    "args",
    [
        ("add-pdfs-dir", "missing"),
        ("eval", "run", "missing-v0", "--task", "retrieval-baseline"),
        ("eval", "report", "999"),
        ("eval", "export-blind", "999", "--output", "blind.jsonl"),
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
