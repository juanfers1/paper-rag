"""S01 emergency-containment capability gates (forensic remediation roadmap, card S01).

Each gate fails closed unless the matching ``CapabilitiesConfig`` field has been
widened to permit the capability. Production config pins these to ``Literal[False]``
so "enabled" is un-validatable in YAML; only a reviewed code change plus the
roadmap exit chain passing can lift a gate. See
``docs/plans/hardening-s01-emergency-containment.md`` for the exit conditions.

These gates are the single seam consulted at every trust boundary:
- remote RAG generation (``core.ask``)
- real Lean execution (``gui.deps.lean_compiler`` / ``cli._lean_compiler``)
- untrusted PDF ingestion (``gui.views.browse.upload_paper`` / ``cli._add_one``)
"""

from __future__ import annotations

from paper_rag.config import AppConfig
from paper_rag.errors import PaperRagError


class CapabilityDisabled(PaperRagError):
    """A capability is containment-disabled (S01) until its exit chain passes.

    Raised at a trust boundary before any provider send, host process launch,
    or request-body buffering. The GUI's exception handler renders it as an
    honest "this capability is containment-disabled" card.
    """

    def __init__(self, capability: str, *, exit_chain: str) -> None:
        self.capability = capability
        self.exit_chain = exit_chain
        super().__init__(
            f"{capability} is containment-disabled (S01) until its remediation exit "
            f"chain passes: {exit_chain}. See docs/plans/hardening-s01-emergency-containment.md."
        )


# Exit chains are documented here as the single source referenced by the gate
# messages, the per-card plan, and the GUI error card. No intermediate card may
# silently lift a gate; re-enabling is a reviewed Literal-widening plus the chain.
_REMOTE_RAG_EXIT = "S03 + S04 + S07 + S08 + S09B + S10"
_REAL_LEAN_EXIT = "S02B + S05 + S06 + S07"
_PDF_INGESTION_EXIT = "S11 + S12A + S12B"


def assert_remote_rag_allowed(config: AppConfig) -> None:
    """Gate for remote RAG generation. Fails closed unless explicitly enabled."""
    if not config.capabilities.remote_rag_generation:
        raise CapabilityDisabled("remote RAG generation", exit_chain=_REMOTE_RAG_EXIT)


def assert_real_lean_allowed(config: AppConfig) -> None:
    """Gate for real (host-subprocess) Lean execution. Fails closed unless enabled.

    Note: this gates only real ``SubprocessLeanCompiler`` construction; test
    fakes (``FakeLeanCompiler``) bypass it entirely and remain available.
    """
    if not config.capabilities.real_lean_execution:
        raise CapabilityDisabled("real Lean execution", exit_chain=_REAL_LEAN_EXIT)


def assert_pdf_ingestion_allowed(config: AppConfig) -> None:
    """Gate for untrusted PDF ingestion. Fails closed unless explicitly enabled.

    Must be consulted before any request-body buffering or parser invocation.
    """
    if not config.capabilities.untrusted_pdf_ingestion:
        raise CapabilityDisabled("untrusted PDF ingestion", exit_chain=_PDF_INGESTION_EXIT)
