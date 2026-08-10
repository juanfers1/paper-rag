"""Descriptive unlock, guard, refusal, and cost telemetry (ADR-028)."""

from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict

from paper_rag.db import ProviderCallsRepo, SocraticSessionsRepo, SocraticTurnsRepo


def _cost_label(total: float, unknown: bool) -> str:
    if unknown and total:
        return f">=${total:.6f} (partial; unknown call cost)"
    if unknown:
        return "unknown"
    return f"${total:.6f}"


def render_socratic_report(
    *,
    sessions: SocraticSessionsRepo,
    turns: SocraticTurnsRepo,
    calls: ProviderCallsRepo,
    project_id: str | None = None,
) -> str:
    """Render persisted Socratic telemetry without tuning any policy.

    ``project_id`` narrows the report to one project's sessions via a scoped SQL
    query (S07 fix, Sol PR #19 review point 2): omitting it preserves the CLI's
    existing whole-database view, but every GUI caller must pass its own
    ``deps.project_id`` so another project's sessions, hint text, and cost never
    reach the response -- the query itself must exclude foreign rows, not a
    post-hoc filter over an unscoped read.
    """

    session_rows = sessions.list_all(project_id=project_id)
    turn_rows = turns.list_all_with_jobs(project_id=project_id)
    turns_by_session: dict[str, list] = defaultdict(list)
    for row in turn_rows:
        turns_by_session[str(row["session_id"])].append(row)

    unlocks = [int(row["unlock_level"]) for row in session_rows if row["unlock_level"] is not None]
    distribution = Counter(unlocks)
    median = statistics.median(unlocks) if unlocks else None
    spoiler_overshoot = 0
    abstained_or_refused: set[str] = set()
    guard_totals: Counter[int] = Counter()
    guard_violations: Counter[int] = Counter()
    session_costs: dict[str, tuple[float, bool]] = {}

    for session in session_rows:
        session_id = str(session["id"])
        rows = turns_by_session.get(session_id, [])
        generated_levels: list[int] = []
        job_ids: list[str] = []
        for row in rows:
            job_ids.append(str(row["job_id"]))
            metadata = json.loads(row["job_metadata_json"] or "{}")
            lineage = metadata.get("socratic_session_job_ids", [])
            if isinstance(lineage, list):
                job_ids.extend(str(value) for value in lineage)
            refused = bool(metadata.get("socratic_refusal"))
            if not bool(metadata.get("grounded", True)) or refused:
                abstained_or_refused.add(session_id)
            if refused:
                continue
            level = int(row["level"])
            attempts = metadata.get("guard_attempts", [])
            reports = [value for value in attempts if isinstance(value, dict)]
            if reports:
                guard_totals[level] += len(reports)
                guard_violations[level] += sum(
                    1 for report in reports if report.get("passed") is False
                )
            else:
                guard_totals[level] += 1
                if not bool(row["guard_passed"]):
                    guard_violations[level] += 1
            if bool(row["guard_passed"]):
                generated_levels.append(level)
        unlock_level = session["unlock_level"]
        if unlock_level is not None and generated_levels:
            spoiler_overshoot += max(0, max(generated_levels) - int(unlock_level))
        provider_rows = calls.list_for_jobs(list(dict.fromkeys(job_ids)))
        successful = [row for row in provider_rows if row["status"] == "ok"]
        total = sum(
            float(row["estimated_cost_usd"])
            for row in successful
            if row["estimated_cost_usd"] is not None
        )
        unknown = any(row["estimated_cost_usd"] is None for row in successful)
        session_costs[session_id] = (total, unknown)

    collection_counts: dict[str, Counter[str]] = defaultdict(Counter)
    for session in session_rows:
        collection = str(session["collection"] or "default")
        collection_counts[collection]["sessions"] += 1
        if session["unlock_level"] is not None:
            collection_counts[collection]["unblocked"] += 1
        if str(session["id"]) in abstained_or_refused:
            collection_counts[collection]["abstained_or_refused"] += 1

    lines = [
        "# Socratic unlock telemetry",
        "",
        "Descriptive only: this report does not tune contracts, prompts, escalation, or gates.",
        "",
        f"- Sessions: {len(session_rows)}",
        f"- Sessions unblocked: {len(unlocks)}",
        f"- Median unlock level: {f'N{median:g}' if median is not None else 'n/a'}",
        f"- Spoiler overshoot (levels served beyond unlock): {spoiler_overshoot}",
        f"- Sessions abstained/refused: {len(abstained_or_refused)}",
        "",
        "## Unlock-level distribution",
        "",
        "| level | sessions |",
        "|---|---:|",
    ]
    for level in (1, 2, 3, 4):
        lines.append(f"| N{level} | {distribution[level]} |")

    lines.extend(
        [
            "",
            "## Guard violations by level",
            "",
            "| level | violations | guarded attempts | rate |",
            "|---|---:|---:|---:|",
        ]
    )
    for level in (1, 2, 3, 4):
        total = guard_totals[level]
        violations = guard_violations[level]
        rate = violations / total if total else 0.0
        lines.append(f"| N{level} | {violations} | {total} | {rate:.1%} |")

    lines.extend(
        [
            "",
            "## Corpus summary",
            "",
            "| collection | sessions | unblocked | abstained/refused |",
            "|---|---:|---:|---:|",
        ]
    )
    for collection, counts in sorted(collection_counts.items()):
        lines.append(
            f"| {collection} | {counts['sessions']} | {counts['unblocked']} | "
            f"{counts['abstained_or_refused']} |"
        )

    lines.extend(
        [
            "",
            "## Cost per session",
            "",
            "| session | collection | status | estimated cost USD |",
            "|---|---|---|---:|",
        ]
    )
    for session in session_rows:
        session_id = str(session["id"])
        total, unknown = session_costs[session_id]
        lines.append(
            f"| {session_id} | {session['collection'] or 'default'} | {session['status']} | "
            f"{_cost_label(total, unknown)} |"
        )

    if len(session_rows) < 20:
        lines.extend(
            [
                "",
                "> Small-n warning: fewer than 20 sessions; treat distributions as provisional.",
            ]
        )
    lines.append("")
    return "\n".join(lines)
