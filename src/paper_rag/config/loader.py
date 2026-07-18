"""Environment loading (ADR-004): secrets come only from the process env and `.env`."""

import os
from pathlib import Path

from dotenv import dotenv_values


def load_env(dotenv_path: Path | None = None) -> dict[str, str]:
    """Merge `.env` (if present) under the real environment. Real env wins."""
    merged: dict[str, str] = {}
    candidate = dotenv_path if dotenv_path is not None else Path(".env")
    if candidate.exists():
        merged.update({k: v for k, v in dotenv_values(candidate).items() if v is not None})
    merged.update(os.environ)
    return merged
