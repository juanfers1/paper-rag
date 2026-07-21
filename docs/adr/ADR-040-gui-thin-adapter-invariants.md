# ADR-040 — GUI is a thin adapter; enforced by architecture invariants

Status: accepted (PR-5).

The `gui/` package must not import provider SDK clients, must not `import subprocess` or
call `os.system/exec*/spawn*`, must not emit a `PROOF_*` status, and must not `print` (uses
`logging`). These mirror the Socratic/formalization invariants
(`test_socratic_package_never_imports_provider_clients_directly`,
`test_formalization_package_never_imports_provider_clients_directly`,
`test_formalization_package_never_reaches_a_proof_verification_status`), the
`test_library_code_does_not_print_outside_cli` rule, and the F7 untrusted-execution
confinement (`test_untrusted_lean_process_execution_is_confined_to_sandbox_module`),
extended to include `gui/`.

Generation and Lean execution happen only in their existing homes: model calls flow through
`policy/` + `providers/`; Lean runs only inside `formalization/sandbox.py`. `GuiDeps` holds
long-lived expensive objects (database, `VectorStore`, embedding indices, `PolicyEngine`) and
builds per-request `AskDeps` / `SocraticDeps` / `FormalizationDeps` with fresh connections,
mirroring `Runtime` in `cli.py`. A `LeanCompiler` is constructed by `GuiDeps.lean_compiler()`
via the public `SubprocessLeanCompiler` re-export — `gui/` never imports `subprocess` itself.
