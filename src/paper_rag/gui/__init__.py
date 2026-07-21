"""Thin web GUI for paper-rag (PR-5, ADR-036..040).

Public surface: ``create_app`` (pure FastAPI factory), ``GuiDeps`` (long-lived dependencies),
``run_server`` (operator entry point). The GUI is a thin adapter over the existing engines;
it contains no business logic, no provider clients, and no subprocess use.
"""

from paper_rag.gui.access import (
    assert_collection_accessible,
    visible_collections,
)
from paper_rag.gui.actions import CostPreview, describe_will_run, preview_generation
from paper_rag.gui.app import ClientFactory, create_app, run_server
from paper_rag.gui.deps import GuiDeps, ProviderFactory

__all__ = [
    "ClientFactory",
    "CostPreview",
    "GuiDeps",
    "ProviderFactory",
    "assert_collection_accessible",
    "create_app",
    "describe_will_run",
    "preview_generation",
    "run_server",
    "visible_collections",
]
