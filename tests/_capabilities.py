"""Test-only helper: enable S01 containment capabilities on an AppConfig.

Production config.yaml does not set these fields, so the fail-closed defaults
apply. Tests that legitimately exercise remote RAG, real Lean (via fakes), or
PDF ingestion enable them here. Lives in ``tests/`` (excluded from the shipped
package) so it cannot leak into production.
"""

from __future__ import annotations

from paper_rag.config import AppConfig
from paper_rag.config.schema import CapabilitiesConfig


def enable_all_capabilities(config: AppConfig) -> AppConfig:
    """Return a config copy with all three S01 capabilities enabled (test only)."""
    enabled = CapabilitiesConfig(
        remote_rag_generation=True,
        real_lean_execution=True,
        untrusted_pdf_ingestion=True,
    )
    return config.model_copy(update={"capabilities": enabled})
