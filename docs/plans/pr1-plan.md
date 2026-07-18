# PR-1 Implementation Plan — ProofUnit segmentation ×50 + technique-card extraction
**Author:** Claude Fable 5 (planner role)
**Implements:** PR-1 as scoped by PR-0 spec §18 ("Próximo PR recomendado") and §19, plus the
PR-1 obligations created by PR-0 decisions (PR-0 plan §9): golden set A migration
`paper_id`/`span_hint` → `proof_id` (spec §10), `ProofUnit` segmentation, mypy revisit (ADR-002).
**Spec status:** there is no separate PR-1 spec yet. Until the owner approves one, THIS plan is
the scope authority for PR-1, and the PR-0 spec remains authoritative for everything it defines
(schema conventions §5, idempotency §6, policy order §4.3, provenance §4.4, A.4 anti-defects).
If a PR-1 spec lands later, precedence reverts to `spec > plan` and conflicts are escalations.
**Audience:** Implementer (GPT-5.6 Sol), Debugger (Kimi K3), human owner.

---

## G. Entry gate — do not start implementation until ALL of these hold
1. PR-0 acceptance (PR-0 spec §17) demonstrated on Python ≥3.12 by the owner or CI — including
   the items the sandbox could not verify (full install with `sentence-transformers`).
2. PR-0 merged and pushed; working tree clean.
3. Escalation file `docs/handoffs/01-…` reviewed by the owner; any spec-mismatch fixes folded
   into PR-0 before PR-1 begins (never into PR-1 as drive-by changes).
4. Owner confirms the two open parameters in §Q below (validation threshold, segmentation models).

PR-0 spec §18: "No comenzar PR-1 sin cerrar PR-0." Planning is allowed; code is not.

## 0. Agent protocol
Unchanged from PR-0 plan §0 (roles, precedence, handoff artifacts in `docs/handoffs/`,
escalation templates §8, scope discipline). Numbering of handoff files continues.

## 1. Objective
Turn indexed papers into a validated library of **ProofUnits** (statement + proof segments with
stable ids), extract **technique cards v1** for validated units through the cheap-model task
already configured in PR-0, make batch **jobs resumable** (no full-corpus reprocessing — the
A.4 defect class), and **migrate golden set A** positives to `proof_id` so PR-2's retrieval
work can be measured against proof-level ground truth.

Explicitly OUT (PR-0 spec §3/§19 still governs): final taxonomy, RRF, three-retrieval fusion,
relevance gate, concepts/discovery, arXiv/Semantic Scholar, Lean execution, GUI, MCP.
The verification guard from PR-0 (`domain/verification.py`) is untouched: nothing in PR-1
creates Lean artifacts or moves anything toward `PROOF_VERIFIED`.

## 2. New ADRs (append-only; Implementer copies to `docs/adr/` in N0)

**ADR-012 — ProofUnit data model and identity.** New tables `proof_units` and
`technique_cards` only (the rest of spec §5.2 stays future). A ProofUnit references
`source_documents` via `paper_id` (external_id) and locates itself by character offsets into
the text produced by the PR-0 ingest at a given `parser_version` — offsets are meaningless
across parser versions, so `parser_version` is stored on every unit and checked on read.
`proof_unit_id = "pu-" + sha256(canonical_json({paper_id, char_start, char_end, parser_version}))[:16]`
— deterministic and content-addressed: re-running segmentation that proposes the same
boundaries yields the same id (idempotent persistence, add-or-skip like `add_chunks`).
Unit status lifecycle: `proposed → validated | rejected` (human decision only; no auto-validate).
Migration `0002_proof_units.sql`; applied PR-0 migrations are never edited.

**ADR-013 — Segmentation pipeline shape.** Segmentation is a per-paper LLM job through the
existing stack: `generate_with_policy` → task `segmentation` (new config task; requires
`structured_output`) → jobs table with the §6 idempotency key (input = paper `content_hash`,
plus `parser_version`, `prompt_version = seg_v1`, model, params, config hash). The model
returns JSON proposals `{statement_span, proof_span, statement_kind}` validated by pydantic
before anything persists; unparseable output → job `failed` with `MalformedResponseError`, the
batch continues. One job per paper is the checkpoint unit: a batch run skips papers whose job
(same idempotency key) already `succeeded` — this is the regression guard against A.4
"reprocesaba todo el corpus". `on_exhaustion: pause` (budget) marks the batch `paused`, not failed.

**ADR-014 — Segmentation validation protocol.** Validation reuses the PR-0 blind-review
mechanics: `segment export-review` writes proposed units (statement/proof text, no model
names) to JSONL; a human marks `verdict: valid | invalid | fix` (+ corrected offsets);
`segment import-review` applies verdicts, flips status, and records reviewer + timestamp in
unit metadata. The PR-1 metric is **segmentation precision** = validated / reviewed, computed
per run and stored as an evaluation run (`task_name = segmentation-validation`) so it lands in
the same reporting path as PR-0 metrics. Target threshold: §Q1 (owner). "×50" is an
operational goal: the harness must make reaching ≥50 *validated* units a matter of running
documented commands on the owner's corpus — tests prove the machinery on fixtures (≥3 units),
the runbook (docs) covers the ×50 run.

**ADR-015 — Technique cards v1.** A card belongs to exactly one *validated* ProofUnit
(extraction refuses `proposed`/`rejected` units). Schema: `{id, proof_unit_id,
techniques: list[str] (free vocabulary v0 — the final taxonomy is out of scope),
summary, evidence_quotes: list[str], taxonomy_version: "open-v0"}`. `taxonomy_version` feeds
the §6 idempotency key, so introducing a real taxonomy later re-keys extraction instead of
silently mixing vocabularies. Extraction runs through the existing `technique_cards` task
(cheap models, `max_cost_per_job_usd`, `on_exhaustion: pause` — pause behavior must be tested,
it was configured but never exercised in PR-0). Cards store full provenance via their job.

**ADR-016 — Golden set A migration to proof_id.** New dataset version `analogies-v1`:
each v0 positive `(paper_id, span_hint)` maps to the validated ProofUnits of that paper whose
span overlaps the hint when the hint is checkable (quote containment against unit text);
positives with no checkable mapping are emitted to a `needs-annotation.jsonl` for the owner —
the tool never guesses. The importer gains `schema_version: v1` (positives carry `proof_id`)
while keeping v0 importable (PR-2 comparisons need both). Hit rule v1: a retrieved chunk hits
a positive when the chunk's span overlaps that `proof_id`'s span (chunk offsets come from the
PR-0 chunker; parser_version must match). Both rules stay implemented side by side, selected
by dataset schema version.

**ADR-017 — mypy adoption (revisits ADR-002, does not edit it).** PR-1 adds `mypy` (dev dep +
gate next to ruff): strict-ish on `src/paper_rag` (`disallow_untyped_defs`,
`no_implicit_optional`), with `ignore_missing_imports` for `chromadb`, `sentence_transformers`,
`langchain_text_splitters`. Tests excluded in PR-1. Rationale: the codebase is young enough
that adoption is cheap now and only gets dearer.

## 3. Repository layout (deltas only)
```text
migrations/0002_proof_units.sql
src/paper_rag/segmentation/        # models.py, segmenter.py, batch.py, review.py
src/paper_rag/cards/               # models.py, extractor.py
src/paper_rag/eval/migrate_golden.py
tests/test_segmentation*.py, tests/test_cards.py, tests/test_golden_migration.py
docs/adr/ADR-012..017-*.md
docs/runbooks/pr1-segmentation-x50.md   # the operational ×50 procedure
```

## 4. Interfaces (frozen for PR-1 — changes require escalation)
```python
# segmentation/models.py
class ProofUnit(BaseModel):
    id: str; paper_id: str; statement_text: str; proof_text: str
    char_start: int; char_end: int; parser_version: str
    status: Literal["proposed", "validated", "rejected"]
    job_id: str                       # provenance (jobs table)

class SegmentationProposal(BaseModel):   # what the model must return, validated strictly
    statement_span: tuple[int, int]; proof_span: tuple[int, int]
    statement_kind: Literal["theorem", "lemma", "proposition", "corollary", "other"]

# segmentation/segmenter.py — one paper, one job, idempotent
def segment_paper(paper_id: str, *, deps: SegmentDeps) -> SegmentReport
# segmentation/batch.py — resumable batch (checkpoint = job per paper)
def run_segmentation(paper_ids: list[str] | None, *, deps: SegmentDeps,
                     resume: bool = True) -> BatchReport   # None = whole corpus
# segmentation/review.py
def export_review(out: Path, *, deps) -> int               # proposed units, model-blind
def import_review(path: Path, *, deps) -> ReviewReport     # verdicts -> status flips + metric run

# cards/extractor.py — validated units only; resumable; pause on budget exhaustion
def extract_cards(unit_ids: list[str] | None, *, deps: CardDeps,
                  resume: bool = True) -> BatchReport

# eval/migrate_golden.py
def migrate_golden_to_proof_ids(v0_path: Path, out_path: Path, *, deps) -> MigrationReport
    # MigrationReport: mapped, needs_annotation, skipped_no_match_cases

# db: ProofUnitsRepo, TechniqueCardsRepo (narrow methods, same style as PR-0 repos)
```
Invariants: segmentation and extraction go through `generate_with_policy` (policy before
routing, per PR-0 spec §4.3) — never a provider client directly; every unit/card is reachable
from a job (spec §4.4 traceability); `extract_cards` on a non-validated unit raises; re-running
any batch with unchanged inputs performs zero provider calls.

## 5. Milestones (strict order; each ends green: pytest + ruff + mypy, committed)
- **N0 — Gate + scaffolding.** Verify §G. Copy ADR-012..017. Migration `0002` + repos +
  round-trip tests. Add `segmentation` task to `config.yaml` (§Q2 models;
  `require_structured_output: true`). mypy gate added and repo brought clean (ADR-017).
- **N1 — Segmenter.** `segment_paper` end-to-end against fake provider on fixture PDFs:
  proposals validated, units persisted with deterministic ids, malformed model output → failed
  job, nothing persisted, batch continues.
- **N2 — Resumable batch.** `run_segmentation` with checkpoint tests: kill mid-batch → rerun
  skips succeeded jobs (zero provider calls for them); changed prompt_version re-keys; budget
  exhaustion → `paused` and resumable. Regression test named for A.4 ("no full-corpus reprocessing").
- **N3 — Validation loop.** export-review (contains no model identity — test), import-review,
  status flips, precision metric persisted as an evaluation run + report rendering.
- **N4 — Technique cards v1.** Extraction over validated units; refuses non-validated;
  idempotent by taxonomy-aware key; `on_exhaustion: pause` exercised in a test.
- **N5 — Golden migration.** v0→v1 migrator + `needs-annotation` path; importer accepts v1;
  hit rule v1 unit-tested with fixture-derived units; v0 datasets still import and run.
- **N6 — CLI + runbook.** `paper-rag segment run|status|export-review|import-review`,
  `paper-rag cards extract`, `paper-rag golden migrate` (names final unless owner objects at
  gate); `docs/runbooks/pr1-segmentation-x50.md` — the exact ×50 procedure, resumable at every step.
- **N7 — Hardening + delivery note** per PR-0 spec §18 format.

## 6. Definition of done
1. Fixtures → ≥3 ProofUnits proposed, reviewed via the loop, validated; ids stable across re-runs.
2. Interrupted segmentation batch resumes with zero repeated provider calls (tested).
3. Technique cards exist only for validated units; job/cost/provenance complete per §4.4.
4. Budget pause behavior demonstrated for `technique_cards` task.
5. `analogies-v1` produced from v0 with an explicit needs-annotation remainder; both schema
   versions import; hit rules v0 and v1 both tested.
6. pytest + ruff + mypy green; migrations 0001→0002 apply cleanly on an empty DB and on a PR-0 DB.
7. Runbook lets the owner reach ×50 validated units without reading source.
8. Nothing from the exclusion list (§1) implemented; ideas parked in `docs/backlog.md`.

## 7. Test-plan mapping
`tests/test_segmentation_unit.py` (ids, proposal validation), `test_segmentation_batch.py`
(resume/checkpoint/pause), `test_segmentation_review.py` (blindness, status flips, metric),
`test_cards.py`, `test_golden_migration.py`, plus `test_db.py` additions for migration 0002.
Default run remains network-free; provider fakes and hash embedder from PR-0 are reused.

## 8. Handoffs
PR-0 plan §8 templates apply unchanged; file numbering continues from the last PR-0 handoff.

## Q. Open parameters — owner must answer at the gate (§G.4)
- **Q1:** minimum segmentation precision to call the ×50 batch acceptable (recommendation: 0.8;
  below it, prompt iteration before scaling to the full corpus).
- **Q2:** model chain for the new `segmentation` task (recommendation:
  `anthropic/claude-sonnet-5` primary, `anthropic/claude-fable-5` fallback — structured output
  is required, which excludes the current opencode-go entries as configured).

## 9. Pattern note for PR-2
PR-2 (three retrievals + RRF + relevance gate, re-evaluation against golden set A) will need:
`analogies-v1` (from N5), chunk↔proof_id mapping (ADR-016), and per-signal
`retrieval_results.signal` values reserved in PR-0 (`statement`, `technique`, `lexical`, `rrf`).
ADR numbering for PR-2 starts at ADR-018.
