# ADR-035 — Cost-cap exhaustion has no PAUSED verification status

Status: accepted (PR-4)

Unlike Socratic sessions (which have a `paused` lifecycle status distinct from
`VerificationStatus`), `VerificationStatus` (spec §4.1) has no `PAUSED` member — its only
non-forward, non-terminal transition target is `FAILED`. A formalization session whose cost cap
would be exceeded before a model call is therefore marked `FAILED` (terminal): the owner starts
a new session (optionally with a raised `max_cost_per_session_usd`) to retry, rather than
resuming the same session id. This keeps the verification state machine exactly as PR-0 defined
it in `domain/verification.py::ALLOWED_TRANSITIONS` — no state is added, and no formalization
code path treats `FAILED` as resumable.
