# ADR-FUTURE — Deferred domain entities

Status: documented for future migration; no PR-0 tables created.

PR-0 intentionally has no physical tables for `sections`, `theorem_statements`,
`proof_units`, new `text_chunks`, `technique_cards`, `formalization_sessions`,
`compiler_runs`, `repair_attempts`, `verified_artifacts`, or `axiom_audits`.

These entities enter only with the PR that uses them, through new append-only migrations.
In particular, a future verified artifact must reference compiler/audit evidence and pass
the `VerificationEvidence` guard; elaborated statements cannot be represented as verified
proofs. This note satisfies spec §5.2 without speculatively fixing schemas before their
consumers exist.
