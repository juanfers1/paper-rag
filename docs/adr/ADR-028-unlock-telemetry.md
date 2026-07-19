# ADR-028 — Unlock telemetry

Status: accepted (PR-3)

`socratic unblocked <session> --level Nk [--note]` records the level that unlocked the user and
closes the session as `unblocked`. `socratic report` renders unlock-level distribution, median unlock
level, spoiler overshoot (levels served beyond the recorded unlock level), refused or abstained
sessions, guard-violation rate by level, and cost per session from each session turn's provider calls.

Telemetry is descriptive and never auto-tunes prompts, contracts, escalation, or retrieval gates.
Reports carry a small-sample warning for fewer than twenty sessions. Unknown provider prices remain
unknown rather than being treated as zero.
