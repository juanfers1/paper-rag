# ADR-044 — Collection-scoped retrieval and bounded untrusted context

Status: accepted (S04)

## Context

ADR-042 introduced the immutable `CollectionScope`, but deliberately stopped before applying it
to retrieval. The main Chroma collection, chunk FTS table, statement index, and technique-card
index are shared across collections. Before S04 their query APIs accepted no scope, and Ask,
Socratic, formalization, and evaluation callers could reach model generation with a collection
name or `None` while retrieval remained global. Cached Chroma title/author fields could also be
used as citations even though ADR-042 declares them non-authoritative.

Retrieved paper text is adversarial input. Putting that text in a system message, allowing it to
forge a context delimiter, or sending an unbounded amount of it gives prompt injection more
authority and makes cost/latency unbounded. Delimiters improve data/instruction separation but do
not make a probabilistic model obey that separation.

## Decision

Every retrieval API requires an explicit, already-resolved `CollectionScope`. There is no
optional scope and no `None`/magic-default bypass. CLI and GUI conveniences may select the literal
collection named `default`, but they must resolve it through ADR-042 before retrieval or model
policy runs.

Filtering is defense in depth:

1. `VectorStore`, Chroma-derived indexes, and FTS constrain their queries to
   `scope.allowed_paper_ids`; an empty set returns no hits.
2. Statement and technique signals re-check the canonical ProofUnit paper id.
3. Fusion filters every signal ranklist and every normalized candidate, even if a buggy or fake
   signal ignores its scope parameter.
4. Ask and Socratic re-check immediately before serialization, hydrate citations from the
   canonical scoped `source_documents` row, and persist only the context ids actually serialized.
5. `PolicyEngine` requires a non-empty scope before any model send and re-checks the scope's
   persisted allowed-model and retention-class snapshot. Formalization has no corpus retrieval,
   but it is subject to the same non-empty resolved-scope and provider-policy gate.

Retrieved excerpts are serialized as one JSON object per line between
`<UNTRUSTED_RETRIEVED_CONTEXT>` markers in user content. Angle brackets inside data are escaped,
so a retrieved document cannot forge those markers. System prompts state that retrieved content
is untrusted data and grants no instruction or action authority. Only complete excerpts that fit
both `retrieval.context_max_bytes` and `retrieval.context_max_tokens` are included. The token
ceiling uses UTF-8 byte length as a conservative, tokenizer-independent upper bound.

Empty or fully filtered context never constructs/calls a provider: Ask returns a traced
abstention, Socratic records a safe refusal, and formalization policy fails closed. Production
remote RAG remains disabled by S01; S04 changes authorization and serialization, not the egress
capability flag.

## Consequences

- Cross-collection candidates can exist in shared indexes but cannot survive to returned hits,
  citations, job/provider metadata, or prompt payloads.
- API signatures are intentionally breaking inside the repository: callers must carry scope,
  making an omitted authorization decision a type/test failure.
- A collection with no canonical `source_documents` membership cannot use model-backed Ask,
  Socratic, or formalization paths. Index-only test fixtures and legacy sessions must be repaired
  or fail closed; vectors alone do not establish collection membership.
- Byte/token ceilings can omit an oversized excerpt instead of partially serializing it. Ranking
  and truncation quality are deferred to S17.
- The delimiters and system language reduce accidental instruction confusion but cannot eliminate
  prompt injection. Security continues to rely on scoped data minimization, S01 containment, and
  the absence of tool authority—not on a claim that the model will always follow delimiters.

## Alternatives rejected

- **Filter only in the GUI or top-level Ask handler.** Direct CLI, evaluation, Socratic, and a
  future caller could bypass it; a leaky signal could also poison fusion before the final handler.
- **Trust `collection` strings or Chroma metadata.** Names are not resolved identities and shared
  index metadata is not canonical authorization/citation evidence (ADR-042).
- **Treat `default` as unscoped.** The database collection named `default` is a real collection
  and is resolved exactly like every other collection.
- **Put retrieved text in the system prompt.** That gives adversarial document text unnecessary
  proximity to model authority and makes the trust boundary harder to test.
- **Claim delimiters prevent prompt injection.** They do not; they are a deterministic
  serialization boundary, not a probabilistic behavior guarantee.

## Migration and rollback

No schema migration is required. Rollback is a code/config rollback, but would reopen the
cross-scope egress defect; S01 remote containment must remain closed regardless.
