# ADR-024 — Socratic sessions: model, persistence, and privacy

Status: accepted (PR-3)

Socratic tutoring state is canonical local SQLite state. Migration
`0005_socratic_sessions.sql` adds only `socratic_sessions` and `socratic_turns`. A session stores
the user's theorem statement, current progress, optional collection, lifecycle status, and optional
unlock outcome. A turn stores one N1–N4 hint, its job, deterministic guard result, and the frozen
retrieval context IDs. `(session_id, level)` is unique so a level is idempotent within a session.

The privacy boundary follows spec §5.1: statements, progress, and hints may live in the user's local
database, just like local PDFs. `provider_calls` continues to store hashes, usage, cost, and metadata
only—never prompt or response content. Every persisted turn references a job, preserving the §4.4
trace from session to generation and provider metadata. The future entities in §5.2 remain untouched.
