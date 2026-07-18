# ADR-004 — Configuration

Status: accepted (PR-0)

Pydantic v2 models. Non-secret config in `config.yaml` (providers, models, tasks, paths, chunking params); secrets only in `.env` (`ANTHROPIC_API_KEY`, `OPENCODE_API_KEY`, …) loaded via python-dotenv. `config_hash` = sha256 over the canonical JSON dump of the *validated non-secret* config; stored on every run/record that the spec requires provenance for. Startup validates config fully before any command runs (spec §7).
