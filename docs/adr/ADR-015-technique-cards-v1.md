# ADR-015 — Technique cards v1

Status: accepted (PR-1)

Exactly one card may exist for a validated ProofUnit and taxonomy version. V1 stores free-vocabulary
techniques, a summary, evidence quotes, and taxonomy `open-v0`; extraction rejects proposed or
rejected units. The taxonomy version participates in job identity so later taxonomies do not mix
silently with open-v0 output.

Extraction uses the existing `technique_cards` policy task, stores provider/job provenance, resumes
unit by unit, and pauses when its configured budget is exhausted.
