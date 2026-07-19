from __future__ import annotations

import json
from pathlib import Path

import pytest

from paper_rag.config import AppConfig
from paper_rag.core import ingest_pdf
from paper_rag.db import (
    Database,
    EvaluationRunsRepo,
    JobsRepo,
    ProofUnitsRepo,
    SourceDocumentsRepo,
    ensure_bootstrap,
)
from paper_rag.errors import EvalError
from paper_rag.eval import render_report
from paper_rag.segmentation import (
    ReviewDeps,
    export_review,
    import_review,
    proof_unit_id,
)

FIXTURES = Path(__file__).parent / "fixtures"


def review_env(tmp_path: Path):  # type: ignore[no-untyped-def]
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
providers:
  fake: {type: openai-compatible, base_url: http://example.invalid, requires_api_key: false}
models:
  fake/model: {provider: fake, structured_output: true, retention_class: local-only}
tasks:
  segmentation: {models: [fake/model], require_structured_output: true}
"""
    )
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "review.sqlite3")
    database.migrate()
    ids = ensure_bootstrap(database.connect(), config)
    paper = ingest_pdf(FIXTURES / "category-theory.pdf")
    documents = SourceDocumentsRepo(database.connect())
    document_id = documents.upsert(
        collection_id=ids["default_collection_id"],
        external_id=paper.id,
        title=paper.title,
        content_hash=paper.content_hash,
        metadata={"source_path": str(paper.source_path)},
    )
    jobs = JobsRepo(database.connect())
    job_id, _ = jobs.get_or_create(
        project_id=ids["project_id"],
        task_name="segmentation",
        idempotency_key="review-fixture-job",
        requested_model_id="fake/model",
        prompt_version="seg_v1",
        config_hash=config.config_hash,
        input_content_hash=paper.content_hash,
    )
    units = ProofUnitsRepo(database.connect())
    spans = [((0, 10), (11, 40)), ((50, 60), (61, 90)), ((100, 110), (111, 140))]
    unit_ids: list[str] = []
    for statement_span, proof_span in spans:
        unit_id = proof_unit_id(paper.id, statement_span[0], proof_span[1], "v0")
        unit_ids.append(unit_id)
        units.add_proposed(
            unit_id=unit_id,
            source_document_id=document_id,
            paper_id=paper.id,
            statement_text=paper.text[slice(*statement_span)],
            proof_text=paper.text[slice(*proof_span)],
            char_start=statement_span[0],
            char_end=proof_span[1],
            statement_char_start=statement_span[0],
            statement_char_end=statement_span[1],
            proof_char_start=proof_span[0],
            proof_char_end=proof_span[1],
            statement_kind="other",
            parser_version="v0",
            job_id=job_id,
        )
    runs = EvaluationRunsRepo(database.connect())
    deps = ReviewDeps(
        config=config,
        proof_units=units,
        documents=documents,
        runs=runs,
        repo_root=Path(__file__).resolve().parents[1],
    )
    return paper, unit_ids, units, runs, deps, database


def test_blind_review_validates_three_units_and_persists_precision(
    tmp_path: Path,
) -> None:
    _, unit_ids, units, runs, deps, _ = review_env(tmp_path)
    exported = tmp_path / "review.jsonl"
    assert export_review(exported, deps=deps) == 3
    export_text = exported.read_text()
    assert "job_id" not in export_text
    assert "requested_model" not in export_text
    assert "effective_model" not in export_text
    assert "provider" not in export_text

    rows = [json.loads(line) for line in export_text.splitlines()]
    rows[0].update(verdict="valid", reviewer="owner")
    rows[1].update(
        verdict="fix",
        reviewer="owner",
        corrected_statement_span=[51, 60],
        corrected_proof_span=[61, 91],
    )
    rows[2].update(verdict="valid", reviewer="owner")
    decided = tmp_path / "decided.jsonl"
    decided.write_text("".join(json.dumps(row) + "\n" for row in rows))

    report = import_review(decided, deps=deps)
    assert report.reviewed == report.validated == 3
    assert report.fixed == 1 and report.rejected == 0
    assert report.precision == 1.0
    assert units.count_by_status("validated") == 3
    assert units.get(unit_ids[1]) is None  # corrected boundaries receive a deterministic new id
    for row in units.list_by_status("validated"):
        metadata = json.loads(row["metadata_json"])
        assert metadata["reviewer"] == "owner"
        assert metadata["reviewed_at"]

    eval_run = runs.get(report.evaluation_run_id)
    metrics = json.loads(eval_run["summary_metrics_json"])
    assert eval_run["task_name"] == "segmentation-validation"
    assert eval_run["status"] == "ok"
    assert metrics["segmentation_precision"] == 1.0
    rendered = render_report(report.evaluation_run_id, runs_repo=runs)
    assert "segmentation_precision" in rendered


def test_invalid_review_rejects_unit_and_fails_precision_threshold(tmp_path: Path) -> None:
    _, unit_ids, units, runs, deps, _ = review_env(tmp_path)
    decision = tmp_path / "invalid.jsonl"
    decision.write_text(
        json.dumps(
            {
                "review_id": unit_ids[0],
                "verdict": "invalid",
                "reviewer": "owner",
                "corrected_statement_span": None,
                "corrected_proof_span": None,
            }
        )
        + "\n"
    )
    report = import_review(decision, deps=deps)
    assert report.rejected == 1 and report.precision == 0.0
    assert units.get(unit_ids[0])["status"] == "rejected"
    assert runs.get(report.evaluation_run_id)["status"] == "invalid"


def test_invalid_correction_does_not_partially_apply_prior_decisions(tmp_path: Path) -> None:
    _, unit_ids, units, _, deps, database = review_env(tmp_path)
    decisions = tmp_path / "invalid-correction.jsonl"
    decisions.write_text(
        json.dumps(
            {
                "review_id": unit_ids[0],
                "verdict": "valid",
                "reviewer": "owner",
            }
        )
        + "\n"
        + json.dumps(
            {
                "review_id": unit_ids[1],
                "verdict": "fix",
                "reviewer": "owner",
                "corrected_statement_span": [50, 60],
                "corrected_proof_span": [59, 80],
            }
        )
        + "\n"
    )
    with pytest.raises(EvalError, match="corrected spans are invalid"):
        import_review(decisions, deps=deps)
    assert units.get(unit_ids[0])["status"] == "proposed"
    assert units.get(unit_ids[1])["status"] == "proposed"
    row = database.connect().execute("SELECT COUNT(*) AS n FROM evaluation_runs").fetchone()
    assert row["n"] == 0  # no evaluation run recorded for a rejected review file


def test_fix_colliding_with_existing_unit_raises_eval_error_and_applies_nothing(
    tmp_path: Path,
) -> None:
    """PR-2 finding G.2a: a fix to another unit's boundaries must not surface a
    raw IntegrityError; it is an EvalError naming both unit ids and the review_id."""
    _, unit_ids, units, _, deps, database = review_env(tmp_path)
    decisions = tmp_path / "collision.jsonl"
    decisions.write_text(
        json.dumps(
            {
                "review_id": unit_ids[0],
                "verdict": "fix",
                "reviewer": "owner",
                "corrected_statement_span": [50, 60],
                "corrected_proof_span": [61, 90],
            }
        )
        + "\n"
    )
    with pytest.raises(EvalError) as excinfo:
        import_review(decisions, deps=deps)
    assert unit_ids[0] in str(excinfo.value)  # the review being applied
    assert unit_ids[1] in str(excinfo.value)  # the existing unit at those boundaries
    assert units.get(unit_ids[0])["status"] == "proposed"
    assert units.get(unit_ids[1])["status"] == "proposed"
    row = database.connect().execute("SELECT COUNT(*) AS n FROM evaluation_runs").fetchone()
    assert row["n"] == 0


def test_two_fixes_colliding_on_the_same_new_unit_raise_eval_error(tmp_path: Path) -> None:
    """PR-2 finding G.2b: two fix verdicts in one file mapping to the same new unit id
    collide with each other, not with a stored unit; validation must catch it upfront."""
    _, unit_ids, units, _, deps, database = review_env(tmp_path)
    lines = [
        {
            "review_id": unit_ids[0],
            "verdict": "fix",
            "reviewer": "owner",
            "corrected_statement_span": [150, 160],
            "corrected_proof_span": [161, 190],
        },
        {
            "review_id": unit_ids[1],
            "verdict": "fix",
            "reviewer": "owner",
            "corrected_statement_span": [150, 160],
            "corrected_proof_span": [161, 190],
        },
    ]
    decisions = tmp_path / "double-fix.jsonl"
    decisions.write_text("".join(json.dumps(row) + "\n" for row in lines))
    with pytest.raises(EvalError) as excinfo:
        import_review(decisions, deps=deps)
    assert unit_ids[0] in str(excinfo.value)
    assert unit_ids[1] in str(excinfo.value)
    assert units.get(unit_ids[0])["status"] == "proposed"
    assert units.get(unit_ids[1])["status"] == "proposed"
    row = database.connect().execute("SELECT COUNT(*) AS n FROM evaluation_runs").fetchone()
    assert row["n"] == 0
