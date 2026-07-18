"""Resumable per-paper segmentation batches (checkpoint: one jobs row per paper)."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Literal

from paper_rag.segmentation.models import BatchReport, SegmentReport
from paper_rag.segmentation.segmenter import SegmentDeps, segment_paper

logger = logging.getLogger(__name__)


def run_segmentation(
    paper_ids: list[str] | None,
    *,
    deps: SegmentDeps,
    resume: bool = True,
) -> BatchReport:
    selected = (
        [str(row["external_id"]) for row in deps.documents.list_all()]
        if paper_ids is None
        else list(dict.fromkeys(paper_ids))
    )
    reports: list[SegmentReport] = []
    run_deps = replace(deps, resume=resume)
    for paper_id in selected:
        try:
            report = segment_paper(paper_id, deps=run_deps)
        except Exception as exc:  # noqa: BLE001 - isolate one paper; interrupts still propagate
            logger.exception("segmentation paper failed unexpectedly: %s", paper_id)
            report = SegmentReport(
                paper_id=paper_id,
                status="failed",
                error=f"{type(exc).__name__}: {exc}",
            )
        reports.append(report)
        if report.status == "paused":
            break

    succeeded = sum(report.status == "succeeded" for report in reports)
    skipped = sum(report.status == "skipped" for report in reports)
    failed = sum(report.status == "failed" for report in reports)
    paused = sum(report.status == "paused" for report in reports)
    status: Literal["ok", "partial", "paused"]
    status = "paused" if paused else ("partial" if failed else "ok")
    return BatchReport(
        requested=len(selected),
        succeeded=succeeded,
        skipped=skipped,
        failed=failed,
        paused=paused,
        status=status,
        reports=reports,
    )
