# ADR-023 — Golden v1 carries abstention cases

Status: accepted (PR-2)

Supersedes the ADR-016 'skipped' behavior; does not edit ADR-016.
`migrate_golden_to_proof_ids` copies `no_match: true` examples into
the v1 output unchanged (schema-converted, no positives). Rationale: PR-2's gate metrics need
no_match cases in v1; PR-1 dropped them and only reported the count. A regression test pins the
new behavior; re-migrating an already-migrated v0 file stays idempotent.
