# ADR-012 — ProofUnit data model and identity

Status: accepted (PR-1)

PR-1 adds only `proof_units` and `technique_cards`. A ProofUnit retains both the internal
`source_document_id` foreign key and the public `paper_id`, plus offsets into text produced by
its recorded `parser_version`. Readers reject parser-version mismatches.

Identity is deterministic:
`pu-` + the first 16 hex characters of SHA-256 over canonical JSON containing `paper_id`,
`char_start`, `char_end`, and `parser_version`. Repeated proposals at the same boundaries are
therefore add-or-skip. Status is human-controlled: `proposed → validated | rejected`.

The merged PR-0 already published migration 0002, so the PR-1 schema is migration 0003. This
is the required append-only adaptation to the plan's pre-merge numbering.
