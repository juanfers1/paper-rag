"""Descriptive statement-formalization outcomes, elaboration, and cost telemetry."""

from __future__ import annotations

import json
from collections import Counter, defaultdict

from paper_rag.db import CompilerRunsRepo, FormalizationSessionsRepo, JobsRepo
from paper_rag.formalization.engine import FORMALIZATION_TASK

_SESSION_STATUSES = (
    "DRAFT",
    "INTERPRETATION_PROPOSED",
    "INTERPRETATION_CONFIRMED",
    "STATEMENT_GENERATED",
    "STATEMENT_ELABORATED",
    "FAILED",
)


def _cost_label(total: float, unknown: bool) -> str:
    if unknown and total:
        return f">=${total:.6f} (partial; unknown call cost)"
    if unknown:
        return "unknown"
    return f"${total:.6f}"


def render_formalization_report(
    *,
    sessions: FormalizationSessionsRepo,
    jobs: JobsRepo,
    compiler_runs: CompilerRunsRepo,
    project_id: str | None = None,
) -> str:
    """Render persisted PR-4 telemetry without changing prompts, policy, or state.

    ``project_id`` narrows the report to one project's sessions via a scoped SQL
    query (S07 fix, Sol PR #19 review point 2): omitting it preserves the CLI's
    existing whole-database view, but every GUI caller must pass its own
    ``deps.project_id`` so another project's sessions, statements, and cost never
    reach the response -- the query itself must exclude foreign rows, not a
    post-hoc filter over an unscoped read.
    """

    session_rows = sessions.list_all(project_id=project_id)
    session_ids = {str(row["id"]) for row in session_rows}
    jobs_by_session: dict[str, list[str]] = defaultdict(list)
    elaboration_attempts: set[str] = set()
    for job in jobs.list_for_task(FORMALIZATION_TASK, project_id=project_id):
        metadata = json.loads(job["metadata_json"] or "{}")
        session_id = metadata.get("formalization_session_id")
        if not isinstance(session_id, str):
            continue
        jobs_by_session[session_id].append(str(job["id"]))
        if metadata.get("formalization_step") == "elaboration":
            elaboration_attempts.add(session_id)

    elaboration_attempts.intersection_update(session_ids)
    status_counts = Counter(str(row["status"]) for row in session_rows)
    successful_elaborations = sum(
        1
        for row in session_rows
        if str(row["id"]) in elaboration_attempts and row["status"] == "STATEMENT_ELABORATED"
    )
    attempted = len(elaboration_attempts)
    success_rate = successful_elaborations / attempted if attempted else None
    evidence_rows = sum(
        len(compiler_runs.list_for_session(str(session["id"]))) for session in session_rows
    )
    failure_codes = Counter(
        str(row["error_code"])
        for row in session_rows
        if row["status"] == "FAILED" and row["error_code"] is not None
    )

    rate_label = "n/a" if success_rate is None else f"{success_rate:.1%}"
    lines = [
        "# Statement formalization telemetry",
        "",
        "Descriptive only: this report does not tune prompts, policy, or verification gates.",
        "",
        f"- Sessions: {len(session_rows)}",
        f"- Elaboration attempts: {attempted}",
        f"- Successful elaborations: {successful_elaborations}",
        f"- Elaboration success rate: {successful_elaborations}/{attempted} ({rate_label})",
        f"- Persisted compiler evidence rows: {evidence_rows}",
        "",
        "## Session outcomes",
        "",
        "| status | sessions |",
        "|---|---:|",
    ]
    for status in _SESSION_STATUSES:
        lines.append(f"| {status} | {status_counts[status]} |")

    lines.extend(
        [
            "",
            "## Failure codes",
            "",
            "| error code | sessions |",
            "|---|---:|",
        ]
    )
    if failure_codes:
        for error_code, count in sorted(failure_codes.items()):
            lines.append(f"| {error_code} | {count} |")
    else:
        lines.append("| (none) | 0 |")

    lines.extend(
        [
            "",
            "## Cost per session",
            "",
            "Only successful provider calls contribute USD cost; "
            "Lean compilation has no provider cost.",
            "",
            "| session | collection | status | estimated cost USD |",
            "|---|---|---|---:|",
        ]
    )
    for session in session_rows:
        session_id = str(session["id"])
        total, unknown = jobs.provider_cost_for_jobs(
            list(dict.fromkeys(jobs_by_session.get(session_id, [])))
        )
        lines.append(
            f"| {session_id} | {session['collection'] or 'default'} | {session['status']} | "
            f"{_cost_label(total, unknown)} |"
        )

    if len(session_rows) < 20:
        lines.extend(
            [
                "",
                "> Small-n warning: fewer than 20 sessions; treat rates as provisional.",
            ]
        )
    lines.append("")
    return "\n".join(lines)
