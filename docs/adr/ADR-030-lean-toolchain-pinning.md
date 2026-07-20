# ADR-030 — Lean toolchain pinning and identity

Status: accepted (PR-4)

Lean 4 is installed via `elan`; the Mathlib dependency version is pinned in
`lake-manifest.json`. `toolchain_id` is derived deterministically from the `lean-toolchain`
file content plus a stable hash of `lake-manifest.json`, so every `compiler_runs` row records
exactly which toolchain produced its result (spec §4.4 traceability extended to the compiler
step). The owner provisions `elan` and Mathlib on the host; PR-4 does not install them. When
the pinned toolchain is absent, the sandbox refuses to run
(`FormalizationConfig.refuse_if_toolchain_absent`, default `true`) rather than silently
skipping or falling back to an unpinned toolchain — a compiled result must never be
attributable to an unknown Lean version.
