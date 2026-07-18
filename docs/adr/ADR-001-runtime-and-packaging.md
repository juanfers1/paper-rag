# ADR-001 — Runtime and packaging

Status: accepted (PR-0)

Python ≥3.12. `pyproject.toml` with setuptools backend. Install path is `python -m venv venv && pip install -e ".[dev]"` — matches spec §17 acceptance criterion 1. No uv/poetry (nothing against them; one fewer tool for agents and CI).
