# Runbook — PR-5 Web GUI

## Launch

```bash
paper-rag gui
# → http://127.0.0.1:8787 (loopback only, single-user, no auth)
```

Optional flags:
- `--host 127.0.0.1` (loopback only; non-loopback is refused per ADR-036)
- `--port 8787` (override `config.gui.port`)

## Configuration (`config.yaml`)

```yaml
gui:
  host: 127.0.0.1        # loopback only; LAN bind is out of scope (ADR-036)
  port: 8787
  enable_socratic: true   # show/hide the Socratic surface in nav
  enable_formalize: true  # show/hide the Formalize surface in nav
  csrf_required: true     # per-process CSRF token + same-origin check (§Q4)
```

## Surfaces

| Route | Method | Description |
|-------|--------|-------------|
| `/` | GET | Overview: counts, recent sessions, telemetry links |
| `/papers` | GET | Indexed papers |
| `/collections` | GET | Collections (private hidden by default; `?include_private=1` to reveal) |
| `/ask` | GET | Ask form (mode + collection pickers) |
| `/ask/preview` | POST | Cost preview (no provider call) |
| `/ask` | POST | Confirmed ask (calls `ask()`) |
| `/socratic` | GET | List Socratic sessions |
| `/socratic/start` | GET | Start form |
| `/socratic/start/preview` | POST | Cost preview |
| `/socratic/start` | POST | Confirmed start (calls `start_session()`) |
| `/socratic/{id}` | GET | Session detail with turns + actions |
| `/socratic/{id}/hint/preview` | POST | Cost preview for next hint |
| `/socratic/{id}/hint` | POST | Confirmed hint (calls `request_hint()`) |
| `/socratic/{id}/unblock` | POST | Mark unblocked (no provider call) |
| `/formalize` | GET | List formalization sessions |
| `/formalize/start` | GET | Start form |
| `/formalize/start/preview` | POST | Cost preview |
| `/formalize/start` | POST | Confirmed start (calls `start_formalization()`) |
| `/formalize/{id}` | GET | Session detail with state + interpretation + statement |
| `/formalize/{id}/confirm` | POST | Confirm interpretation (ADR-034 mandatory) |
| `/formalize/{id}/generate/preview` | POST | Cost preview |
| `/formalize/{id}/generate` | POST | Confirmed generate (calls `generate_statement()`) |
| `/formalize/{id}/elaborate` | POST | Elaborate in sandbox (no provider call; Lean subprocess) |
| `/telemetry` | GET | Socratic + formalization reports |
| `/healthz` | GET | Liveness check |

## Private collections (ADR-037)

Private collections are excluded from default listings and pickers. To reveal them:
- `/collections?include_private=1` in the browse view
- Check "Allow private collections" in the Ask/Socratic/Formalize start forms

This is **surface control, not per-identity authorization** — there is no auth under PR-5.

## Cost preview + confirm (ADR-039)

Every action that spends provider budget follows a two-step preview → confirm flow:
1. **Preview**: shows the model chain + `estimate_request_cost` estimate (no provider call)
2. **Confirm**: explicit checkbox required before the provider call proceeds

The estimate is a lower bound; final cost includes retrieval context. Existing cost caps
(ADR-035, per-job/per-request/per-session budgets) remain authoritative.

## CSRF protection (§Q4)

A per-process CSRF token is embedded in every POST form as a hidden `csrf_token` field.
The ASGI middleware validates the token and the `Origin` header on every state-changing
request. The token rotates on each GUI restart. Disable with `gui.csrf_required: false`
(not recommended).

## Architecture invariants (ADR-040)

- `gui/` imports no provider SDK client and no `subprocess`
- `gui/` never emits a `PROOF_*` status
- GET handlers call no generation/engine/compile functions (AST-enforced)
- Generation flows through `policy/` + `providers/`; Lean runs only in `formalization/sandbox.py`

## Troubleshooting

- **CSRF 403**: restart the GUI (the token is per-process) or clear the form cache.
- **LeanProjectNotConfigured**: set `formalization.lean_project_dir` in `config.yaml` to a
  pinned Lake project directory.
- **Guard violated**: the Socratic N1–N4 guard (ADR-026) withheld the hint; the leaked text
  is not shown. Retry after adjusting the model output or the guard thresholds.
