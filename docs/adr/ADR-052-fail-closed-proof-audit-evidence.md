# ADR-052 — Fail-closed structured proof-audit evidence

Status: accepted (S05)

## Context

Proof search previously derived transitive axioms from compiler stdout/stderr. If no
`depends on axioms` marker appeared, parsing returned an empty list—the same value used for an
explicit clean audit. Candidate-controlled output could contain decoy markers, and missing,
truncated, duplicate, or malformed output was not distinguishable from “no axioms.” Exit status,
zero goals, and a source hash therefore did not prove that the target declaration received one
complete axiom audit.

ADR-043 and ADR-044 were assigned to S07 and S04 before S05 began, despite the roadmap's original
reservation. Rewriting those accepted records would destroy history, so S05 takes the next unused
identifier, ADR-052. The roadmap reservation is corrected in the same change.

## Decision

Verification consumes a `ProofAuditResult` delivered out of band by the trusted execution
backend. Compiler stdout/stderr and their parsed axiom list remain diagnostic only and can never
complete this result.

A successful result has status `complete` and exactly one schema-valid `proof-audit-v1` envelope.
The envelope binds:

- a non-empty audit-attempt id and compiler-attempt id;
- the exact target declaration;
- submitted-source and compiled-source hashes;
- a compiled-artifact hash and manifest-bound toolchain id; and
- the explicit transitive-axiom list, including an explicit empty list.

The verification evidence independently carries the expected identities and hashes. Every field
must match the sole envelope. Exit code must be zero, the target must exist, goals must be zero,
submitted and compiled source hashes must match, `sorryAx` must be absent, and every other axiom
must be allowlisted. Missing identities, a non-`complete` status, zero or multiple envelopes,
malformed fields, or any mismatch fails closed.

All three source/artifact hashes are lowercase 64-hex SHA-256 values. The raw envelope carrier is
limited to JSON-safe values, and envelope instances are always revalidated so Pydantic
`model_construct`/unchecked-copy paths cannot bypass the schema. Successful persistence requires
exactly one matching compiler step and uses the row id returned by that step's insert; duplicate
step/attempt attribution fails rather than being resolved by ordering.

S05 defines and validates the contract. The current host subprocess compiler always reports its
proof audit as `incomplete`, regardless of apparently clean output. S06 supplies the real confined
producer. S01's host-execution capability remains disabled until the full Lean exit chain passes.

Migration `0007_proof_audit_evidence.sql` appends compiler/audit attempt, artifact, status,
envelope, target, hash, and toolchain evidence columns. Historical rows receive only the explicit
`incomplete` status; absent evidence is never reconstructed from old stdout or empty axiom JSON.

## Consequences

- Raw compiler output can no longer turn omission into successful proof evidence.
- Initial-code and generated-candidate success use the same semantic gate.
- Persistence binds a successful result to the exact compiler step, attempts, source, artifact,
  target, and toolchain before updating Lean source or displaying “Goals closed.”
- Existing host compilation and statement elaboration still record diagnostics, but cannot claim
  a complete proof audit.
- Test fakes must explicitly opt into a structured trusted audit; their default is incomplete.
- No `PROOF_*` database status is added and the PR-5 statement-state boundary remains intact.

## Alternatives rejected

- **Treat a missing stdout marker as `[]`.** This is the original fail-open ambiguity.
- **Take the first or last marker from stdout.** Candidate output and truncation remain inside the
  same untrusted channel; marker ordering is not provenance.
- **Infer historical completion.** Old rows cannot prove that one target-bound audit occurred.
- **Accept multiple matching envelopes.** Duplicate/conflicting results are ambiguous and must be
  resolved by the trusted backend, not guessed by verification.
- **Enable host execution while defining the schema.** Isolation and the real producer belong to
  S06 and remain gated by S01.

## Migration and rollback

Migration 0007 is append-only. Rollback may stop reading the new columns but must not reinterpret
their absence or old diagnostic fields as clean proof evidence. Existing migrations 0001–0006
remain byte-identical.
