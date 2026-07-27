# Hardening card S01 — Emergency containment and honest defaults

**Card:** S01 from `docs/plans/forensic-remediation-roadmap.md` (Block A).
**Directive:** issued by Sol/Codex on PR #13 (trace T020); all three S01 gates satisfied.
**Branch:** `fix/s01-emergency-containment`, off latest green `main`.
**Scope authority:** this per-card plan refines interfaces only; the umbrella roadmap card is the outcome/scope authority and may not be expanded here.

## Entry gate

- All three S01 authorization gates satisfied (roadmap approved, owner-merged, explicit directive).
- Branched from green `main` (CI `completed/success` on the branch point).
- Local baseline before any S01 change: pytest **381 passed, 1 skipped**; ruff check/format clean; mypy clean.

## Objective

Prevent the known P0 paths from operating while their structural fixes (S03/S04, S05/S06, S11/S12A/S12B) are pending, by adding **explicit, fail-closed capability gates** at three trust boundaries, and making the UI's local/remote language truthful. No structural fix is implemented in S01; only containment.

## Trust boundaries (mapped; see T022 in trace)

| Boundary | Entry point (file:line) | Gate location |
|---|---|---|
| **A. Remote RAG generation** | `core/ask.py:140` `ask()` → `generate_with_policy` (`policy/engine.py:168`) → `ProviderRegistry.generate` (`providers/registry.py:233`) | new capability check at the top of `ask()` |
| **B. Real Lean execution** | `gui/deps.py:180` `lean_compiler()`; `cli.py:814` `_lean_compiler()` | refuse `SubprocessLeanCompiler` construction when real Lean disabled |
| **C. Untrusted PDF ingestion** | `gui/views/browse.py:141` upload body read; `cli.py:338` `_add_one` → `ingest_pdf` (`core/ingest.py:30`) | refuse before any body buffering / parser invocation |

There is no `CollectionScope` today (S03 adds it); therefore retrieval scope is **unproven** for every collection, which is exactly why Boundary A must fail closed regardless of displayed visibility.

## Design — config-driven fail-closed gates

A new `CapabilitiesConfig` section on `AppConfig` (following the `enable_socratic`/`enable_formalize` precedent in `GuiConfig`). The three dangerous capabilities **default to disabled**:

```python
class CapabilitiesConfig(BaseModel):
    # S01 containment defaults: disabled until the structural exit chain passes.
    # S03+S04+S07+S08+S09B+S10 for remote_rag; S02B+S05+S06+S07 for real_lean;
    # S11+S12A+S12B for untrusted_pdf_ingestion.
    remote_rag_generation: Literal[False] = False
    real_lean_execution: Literal[False] = False
    untrusted_pdf_ingestion: Literal[False] = False
```

`Literal[False]` (matching `FormalizationConfig.network_disabled` / `refuse_if_toolchain_absent`) makes "enabled" **un-validatable in production YAML**, so no operator accidentally turns these on. They can only be enabled via test fixtures that bypass config validation — preserving bounded fakes and local-only/test paths (roadmap rule: "Fakes remain available in tests").

A new `paper_rag/domain/capabilities.py` holds the gate functions:
- `assert_remote_rag_allowed(config)` — raises `CapabilityDisabled` if `remote_rag_generation` is the disabled literal.
- `assert_real_lean_allowed(config)` — same for Lean.
- `assert_pdf_ingestion_allowed(config)` — same for PDF.

`CapabilityDisabled(PaperRagError)` is a new domain error; the GUI's existing exception handler (`gui/app.py::_format_error_context`) renders it as an honest "this capability is containment-disabled" card.

## Tests (rule #2 — failing first, then green)

`tests/test_s01_containment.py` — deterministic, no live providers/secrets/owner corpus:

1. **Remote RAG spy.** A fake `ProviderRegistry` whose `generate()` records calls. `ask()` with a private/default/project/public collection raises before the spy records any call. Assert spy call count == 0.
2. **Lean process spy.** A fake runner records `subprocess.Popen` constructions. With real Lean disabled (default), `deps.lean_compiler()` and `_lean_compiler()` raise `CapabilityDisabled`; no runner is constructed. When a test fixture enables real Lean, `FakeLeanCompiler` still works (tests stay usable).
3. **PDF spy.** A fake `UploadFile` and an `ingest_pdf` spy. The upload route reads **zero body bytes** and invokes the parser **zero times** while ingestion is disabled. Same for the CLI `_add_one` path.
4. **Local-only paths unaffected.** Baseline retrieval (no provider call), `FakeLeanCompiler` elaboration under test fixtures, and existing deterministic tests still pass.
5. **UI truthfulness.** The rendered base template no longer claims "Private to this machine" unconditionally; it reflects whether the selected task can reach a remote provider.

## CI groups (rule #11 — security/concurrency regressions are required, not optional)

Extend `.github/workflows/ci.yml` so the required `test` job is split into named groups, including `security-regressions` and `concurrency`, plus a **sentinel test** that asserts the groups actually execute (a test that fails if its group marker is absent from the run). S01 only adds the security-regressions and concurrency groups and the sentinel; later cards add sandbox/browser/dependency/performance groups.

## Exit conditions (documented; S01 lifts none)

| Capability | Re-enable after | Gate field |
|---|---|---|
| Remote RAG generation | S03+S04+S07+S08+S09B+S10 | `capabilities.remote_rag_generation` |
| Real Lean execution | S02B+S05+S06+S07 | `capabilities.real_lean_execution` |
| Untrusted PDF ingestion | S11+S12A+S12B | `capabilities.untrusted_pdf_ingestion` |

No intermediate card may silently lift a production gate; re-enabling requires widening the `Literal` (a code change reviewed by Sol) and the exit chain above passing.

## Non-goals (explicit)

- No `CollectionScope` / retrieval-scope implementation (S03).
- No confined OCI Lean backend (S06); only the disable gate.
- No bounded/streamed upload storage or confined PDF parser (S12A/S12B); only the refuse gate.
- No S02A dependency lock, no S07 connection isolation, no UI redesign.
- No `PROOF_*` status; S01 emits no verification-state changes.

## Milestones

1. **M1 — Failing tests.** `tests/test_s01_containment.py` reproducing all three P0 paths (rule #2). Commit red.
2. **M2 — Config + domain gates.** `CapabilitiesConfig` + `domain/capabilities.py` + `CapabilityDisabled`. Tests still red at the gate (now the gate raises the right error).
3. **M3 — Wire gates** at the three boundaries. Containment tests go green; local-only paths unaffected.
4. **M4 — UI language + docs.** Truthful local/remote rendering; exit-condition docs.
5. **M5 — CI groups + sentinel.** Security/concurrency groups execute and the sentinel proves it.
6. **M6 — Global checks green + PR.** Full pytest/ruff/format/mypy + current-head CI green; open one S01 PR for Sol/Codex review. GLM does not merge.

## Compatibility / migration / rollback

- **Schema:** no migration. New config section is additive with safe disabled defaults; `AppConfig.config_hash` changes (feeds job idempotency) but no existing job is invalidated incorrectly — disabled capabilities produce no jobs.
- **Backward compat:** operators who relied on `ask()`/Lean/upload working out of the box will see `CapabilityDisabled` errors. This is **intended** containment (release posture is NO-GO). The error card links the exit-chain docs.
- **Rollback:** revert the S01 commit; capabilities return to their pre-containment behavior. No data migration to undo.
