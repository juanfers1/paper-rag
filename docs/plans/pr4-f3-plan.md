# PR-4 F3 Implementation Plan — Sandboxed Lean compiler

**Milestone:** F3 (of the PR-4 plan, `docs/plans/pr4-plan.md` §5).
**Scope in:** the deterministic, sandboxed Lean compiler that F4 will call — `SubprocessLeanCompiler`
(timeout / memory / network per ADR-033), `FakeLeanCompiler` for deterministic tests, toolchain
identity resolution (ADR-030), and toolchain-absent refusal. Delivered green (pytest + ruff + mypy).
**Scope out (later milestones):** wiring the compiler into `elaborate_statement`, persisting
`compiler_runs`, calling `assert_statement_elaborated`, and the `STATEMENT_GENERATED ->
STATEMENT_ELABORATED | FAILED` transition — all F4. CLI is F5. No `PROOF_*` path (that is PR-6);
axiom auditing and `sorryAx` rejection are **not** in F3 — the compiler *collects* transitive
axioms for traceability but never gates on them.

This checkpoint runs untrusted, model-generated Lean for the first time. Every safety property
below (ADR-033) exists because the source is untrusted.

## 1. Interfaces (additive; `lean.py` request/result types stay frozen)

New module `src/paper_rag/formalization/sandbox.py`:

```python
class LeanToolchainError(FormalizationError): ...   # added in errors.py

@dataclass(frozen=True)
class LeanSandboxSettings:
    project_dir: Path            # owner-provisioned Lake project (Mathlib built here)
    toolchain: str               # pinned id from config, e.g. "leanprover/lean4:v4.25.0"
    network_disabled: bool = True
    refuse_if_toolchain_absent: bool = True
    lake_bin: str = "lake"
    @classmethod
    def from_config(cls, formalization: FormalizationConfig, project_dir: Path) -> "LeanSandboxSettings"

def resolve_toolchain_id(project_dir: Path) -> str       # ADR-030 identity
def toolchain_available(settings: LeanSandboxSettings) -> bool
def parse_lean_output(stdout, stderr, *, declaration_name, exit_code) -> tuple[bool, int, list[str]]
def run_sandboxed(argv, *, cwd, env, timeout_s, memory_cap_gb, network_disabled) -> _RawRun

class FakeLeanCompiler:          # implements LeanCompiler Protocol; deterministic, no real Lean
    def __init__(self, *, exit_code=0, timed_out=False, target_declaration_exists=True,
                 unsolved_goals=0, transitive_axioms=("sorryAx",), stdout="", stderr="",
                 duration_ms=1): ...
    def compile(self, request: CompileRequest) -> CompileResult

class SubprocessLeanCompiler:     # implements LeanCompiler Protocol
    def __init__(self, settings: LeanSandboxSettings, *, runner=run_sandboxed): ...
    def compile(self, request: CompileRequest) -> CompileResult
```

`CompileRequest`/`CompileResult`/`LeanCompiler` in `lean.py` are unchanged (plan §4 freeze holds).
`CompileRequest` carries `timeout_s` and `memory_cap_gb`, so those limits come from the **request**;
`LeanSandboxSettings` supplies only host/project facts (dir, pinned toolchain, network policy, bin).

One additive config field (owner-provisioned path has nowhere else to live): `FormalizationConfig.
lean_project_dir: Path | None = None`. Optional, default `None`; existing configs still validate.
This is the only departure from the F0 config surface — flagged for the planner as additive.

## 2. Toolchain identity and refusal (ADR-030)

`resolve_toolchain_id(project_dir)` = `f"{<lean-toolchain content>.strip()}#{sha256(lake-manifest.json)[:12]}"`.
Deterministic, human-readable, and recorded on every `compiler_runs` row (F4). Missing files ->
`LeanToolchainError`.

`toolchain_available(settings)` is true only when: `project_dir` is a dir; `lean-toolchain` and
`lake-manifest.json` exist; the `lean-toolchain` content equals `settings.toolchain` (the pinned
config value — a provisioned-but-wrong version is treated as absent); and `settings.lake_bin`
resolves on `PATH`.

`SubprocessLeanCompiler.compile` refuses (raises `LeanToolchainError`, runs nothing) when the
toolchain is absent and `refuse_if_toolchain_absent` is set — never skips, never falls back to an
unpinned toolchain. It also refuses when `request.toolchain_id != resolve_toolchain_id(project_dir)`
so a result can never be attributed to a toolchain other than the one actually present.

## 3. Sandbox mechanics (ADR-033), in `run_sandboxed`

- **Timeout:** `subprocess.Popen(..., start_new_session=True)` + `communicate(timeout=timeout_s)`;
  on `TimeoutExpired`, `os.killpg(SIGKILL)` the whole session, drain, and return `timed_out=True`.
  A timed-out run is never reported as exit code 0.
- **CPU backstop (always on, every platform):** `preexec_fn` sets `RLIMIT_CPU` to
  `timeout_s + 1` s. This is the portable guarantee that survives even if OS-specific network/memory
  isolation is unavailable.
- **Memory (best-effort):** `preexec_fn` also tries `RLIMIT_AS` = `memory_cap_gb * 1024**3`,
  wrapped in `try/except (ValueError, OSError)` because macOS rejects process-wide address-space
  limits (ADR-033). The parent logs a one-line warning (via `logging`, never `print`) on `darwin`
  that the memory cap is best-effort; Linux enforcement is exact.
- **Network denial:** on Linux, prefix the argv with `unshare --net --` when `unshare` resolves on
  `PATH`; on macOS, wrap with `sandbox-exec` and a deny-network profile. When neither is available,
  the CPU rlimit remains the backstop and the parent logs the degradation. Network wrapping is off
  when `network_disabled` is false (used by tests to avoid unprivileged-namespace flakiness).
- **Minimal environment:** the child gets only `HOME` and a `PATH` of the toolchain `bin` plus the
  standard system dirs — never the parent's full environment (ADR-033).

`run_sandboxed` is command-agnostic (takes argv), which is what makes the real subprocess path
testable with `sleep` / `python3 -c` stubs instead of a real Lean install.

## 4. Compile flow (`SubprocessLeanCompiler.compile`)

1. `toolchain_available` check -> refuse if absent (ADR-030).
2. `resolve_toolchain_id` and compare to `request.toolchain_id` -> refuse on mismatch.
3. Write `request.lean_source` to a scratch `.lean` file inside `project_dir`; if a declaration
   name is found (`statements.first_declaration_name`), append `#print axioms <name>` to collect
   transitive axioms and confirm the declaration exists. `compiled_source_hash =
   stable_hash(request.lean_source)` — hashes the **submitted** statement, not the harness, so it
   matches `submitted_source_hash` in `assert_statement_elaborated` (F4).
4. `run_sandboxed(["lake","env","lean",scratch], cwd=project_dir, timeout_s=request.timeout_s,
   memory_cap_gb=request.memory_cap_gb, network_disabled=settings.network_disabled)`.
5. `parse_lean_output` -> `(target_declaration_exists, unsolved_goals, transitive_axioms)`.
6. Always delete the scratch file (`finally`). Return `CompileResult`.

`parse_lean_output`: `target_declaration_exists` is false on `unknown constant/identifier
'<name>'`, otherwise `exit_code == 0`; `unsolved_goals` counts `unsolved goals` occurrences;
`transitive_axioms` parses `'<name>' depends on axioms: [a, b]` (or `[]` for "does not depend on
any axioms"). Pure and fully unit-testable from canned strings.

## 5. Test matrix (`tests/test_lean_sandbox.py`, no real Lean required)

- `resolve_toolchain_id`: deterministic; manifest change changes the id; missing files raise.
- `toolchain_available`: true with files + matching version + resolvable bin; false on missing
  file, version mismatch, or missing bin.
- `compile` refuses when toolchain absent, and on `toolchain_id` mismatch — and runs nothing.
- `compile` happy path via an **injected fake runner**: asserts assembled argv (`lake env lean`,
  network wrapper when enabled), minimal-`PATH` env, `cwd`, scratch cleanup, `compiled_source_hash
  == stable_hash(source)`, and parsed axioms.
- `compile` records `timed_out=True` from the runner and does not coerce exit code to 0.
- `parse_lean_output`: clean `sorry` (exists, 0 goals, `[sorryAx]`), unknown constant (not exists),
  unsolved-goals count, no-axioms case.
- **Real** `run_sandboxed` (Linux CI): `sleep 5` @ timeout 1 -> `timed_out` and prompt kill;
  `python3 -c` -> captured exit/stdout/stderr; child observes the applied `RLIMIT_CPU` (and
  `RLIMIT_AS` on Linux) via `resource.getrlimit`, proving `preexec_fn` ran.
- `FakeLeanCompiler`: default clean result with hash bound to the request; overrides simulate
  timeout / nonzero exit / missing declaration.

## 6. Acceptance note

A real end-to-end compile (an actual `sorry`-bodied Mathlib statement reaching
`target_declaration_exists=True`, `exit_code=0`) requires the owner-provisioned pinned Lean 4 +
Mathlib toolchain via `elan`, which the host must supply (ADR-030). F3 lands the mechanism and its
deterministic tests; that acceptance run is executed by the owner and recorded in F7.
