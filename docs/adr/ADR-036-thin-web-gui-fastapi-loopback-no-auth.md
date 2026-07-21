# ADR-036 — Thin web GUI: FastAPI, loopback-only, single-user, no auth

Status: accepted (PR-5). Owner decision §Q1, §Q3, §Q6.

The GUI is a FastAPI + Jinja2 server-rendered app launched by `paper-rag gui`, bound to
`127.0.0.1` only (default port `8787`). Per spec §PR-0 constraints (no auth, no multi-user,
no remote), there is no login and no account model; the GUI trusts the local operator. The
`paper-rag gui` CLI command refuses non-loopback `--host` values; LAN/remote deployment is
explicitly out of scope.

Chosen over Streamlit because PR-5 needs mandatory confirm/cost UX (ADR-039), deterministic
server-rendered responses, and unit-testability (FastAPI `TestClient`) that Streamlit does
not cleanly provide; chosen over stdlib `http.server` for routing/validation ergonomics at
acceptable, pinned dependency cost (ADR-011 amendment). Front-end interactivity uses
**HTMX 2.0.9**, vendored locally under `gui/static/vendor/` (no runtime CDN — the tool stays
offline/local-first per §Q6). No SPA, no build step.

The GUI is a **thin adapter** (ADR-040): it constructs the same deps the CLI builds
(`GuiDeps` mirrors `Runtime`'s wiring at `cli.py`) and calls the same engine functions. It
contains no business logic and no direct provider clients. `GuiDeps.provider_factory` takes
`(prompt_version, config)` so it can build a `ProviderRegistry` with the right prompt
version and a per-session config override (e.g. a raised Socratic cost cap) — a structural
correction to the plan's `Callable[[], ProviderRegistry]` signature, which could not have
satisfied the CLI's `runtime.registry(prompt_version=..., config=...)` seam.
