"""GuiDeps: long-lived dependencies for the thin web GUI (ADR-036, ADR-040, ADR-043).

Mirrors the wiring in ``cli.py::Runtime`` without reimplementing it. Holds the expensive
objects (database, embedder-backed store, embedding indices, policy engine, project id)
and builds per-request ``AskDeps`` / ``SocraticDeps`` / ``FormalizationDeps`` from a
connection the *caller* supplies (S07/ADR-043: request- or unit-of-work-scoped, opened via
``request_connection()``, never a shared process-lifetime singleton). The GUI never
imports provider clients or ``subprocess``; the provider factory and the Lean compiler are
constructed via the public re-exports in ``paper_rag.providers`` / ``paper_rag.formalization``.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Literal

from paper_rag.collection_scope import resolve_collection_scope
from paper_rag.config import AppConfig
from paper_rag.core import AskDeps, VectorStore
from paper_rag.db import (
    CollectionsRepo,
    CompilerRunsRepo,
    Database,
    FormalizationSessionsRepo,
    JobsRepo,
    ProofUnitsRepo,
    SocraticSessionsRepo,
    SocraticTurnsRepo,
    TechniqueCardsRepo,
)
from paper_rag.domain.capabilities import assert_real_lean_allowed
from paper_rag.errors import ConfigError, FormalizationError
from paper_rag.formalization import (
    FormalizationDeps,
    LeanCompiler,
    LeanSandboxSettings,
    SubprocessLeanCompiler,
)
from paper_rag.policy import PolicyEngine
from paper_rag.providers import ProviderRegistry
from paper_rag.retrieval import (
    ChunkFtsIndex,
    EmbeddingIndex,
    FusionDeps,
    LexicalSignal,
    StatementSignal,
    TechniqueSignal,
)
from paper_rag.socratic import HINT_PROMPT_VERSION, SocraticDeps

# Provider factory seam: (prompt_version, config, conn) -> ProviderRegistry. S07/ADR-043:
# the connection is now an explicit third argument -- the caller's request-scoped
# connection -- instead of the factory reaching into a shared, process-lifetime one.
ProviderFactory = Callable[[str, AppConfig, sqlite3.Connection], ProviderRegistry]

AskMode = Literal["baseline", "fusion"]


@dataclass(frozen=True)
class GuiDeps:
    """Long-lived GUI dependencies; per-request deps are built on demand from a
    caller-supplied, request-scoped connection (S07/ADR-043)."""

    config: AppConfig
    engine: PolicyEngine
    provider_factory: ProviderFactory
    database: Database
    store: VectorStore
    statements_index: EmbeddingIndex
    cards_index: EmbeddingIndex
    project_id: str

    @contextlib.contextmanager
    def request_connection(self) -> Iterator[sqlite3.Connection]:
        """One connection for the lifetime of a single HTTP request or explicit unit
        of work (ADR-043). Thin delegate to ``Database.connection()``: opens a fresh,
        independent connection and closes it deterministically on every exit path --
        normal return, any raised exception, and cancellation."""
        with self.database.connection() as conn:
            yield conn

    def _fusion_deps(self, conn: sqlite3.Connection, *, top_k: int | None = None) -> FusionDeps:
        proof_units = ProofUnitsRepo(conn)
        retrieval_config = self.config.retrieval.model_copy(
            update={"top_k": top_k or self.config.retrieval.top_k}
        )
        return FusionDeps(
            config=retrieval_config,
            signals={
                "statement": StatementSignal(self.statements_index, proof_units),
                "technique": TechniqueSignal(
                    self.cards_index,
                    TechniqueCardsRepo(conn),
                    proof_units,
                ),
                "lexical": LexicalSignal(ChunkFtsIndex(conn)),
            },
            proof_units=proof_units,
        )

    def _formalization_config(self) -> AppConfig:
        configured = self.config.formalization.lean_project_dir
        resolved = self.config.resolved_lean_project_dir
        if resolved == configured:
            return self.config
        # S02B: one resolver (AppConfig.resolved_lean_project_dir); the GUI's
        # config root is anchored in _build_deps, so relative Lean dirs resolve
        # identically to the CLI instead of silently passing through unresolved.
        return self.config.model_copy(
            update={
                "formalization": self.config.formalization.model_copy(
                    update={"lean_project_dir": resolved}
                )
            }
        )

    def ask_deps(
        self,
        *,
        conn: sqlite3.Connection,
        collection: str | None,
        mode: AskMode,
        top_k: int | None = None,
        prompt_version: str = "ask-v1",
    ) -> AskDeps:
        scope = resolve_collection_scope(
            conn,
            project_id=self.project_id,
            collection_name=collection or "default",
        )
        fusion = self._fusion_deps(conn, top_k=top_k) if mode == "fusion" else None
        return AskDeps(
            store=self.store,
            engine=self.engine,
            providers=None,
            scope=scope,
            connection=conn,
            top_k=top_k or self.config.retrieval.top_k,
            mode=mode,
            fusion=fusion,
            provider_factory=lambda: self.provider_factory(prompt_version, self.config, conn),
            jobs=JobsRepo(conn),
            prompt_version=prompt_version,
        )

    def socratic_deps(
        self,
        *,
        conn: sqlite3.Connection,
        collection: str | None,
        max_cost_per_session_usd: float | None = None,
    ) -> SocraticDeps:
        selected_config = self.config
        if max_cost_per_session_usd is not None:
            values = self.config.model_dump(mode="python")
            values["socratic"]["max_cost_per_session_usd"] = max_cost_per_session_usd
            selected_config = AppConfig.model_validate(values)
        if not collection:
            raise ConfigError("Socratic retrieval requires an explicit collection")
        if collection != "default" and collection not in selected_config.collections:
            raise ConfigError(f"unknown configured collection '{collection}'")
        scope = resolve_collection_scope(
            conn,
            project_id=self.project_id,
            collection_name=collection,
        )
        return SocraticDeps(
            config=selected_config,
            engine=PolicyEngine(selected_config),
            provider_factory=lambda: self.provider_factory(
                HINT_PROMPT_VERSION, selected_config, conn
            ),
            fusion=self._fusion_deps(conn),
            jobs=JobsRepo(conn),
            sessions=SocraticSessionsRepo(conn),
            turns=SocraticTurnsRepo(conn),
            proof_units=ProofUnitsRepo(conn),
            cards=TechniqueCardsRepo(conn),
            scope=scope,
            connection=conn,
            project_id=self.project_id,
        )

    def formalization_deps(
        self,
        *,
        conn: sqlite3.Connection,
        collection: str | None,
    ) -> FormalizationDeps:
        selected_config = self._formalization_config()
        if not collection:
            raise ConfigError("formalization requires an explicit collection")
        if collection != "default" and collection not in selected_config.collections:
            raise ConfigError(f"unknown configured collection '{collection}'")
        scope = resolve_collection_scope(
            conn,
            project_id=self.project_id,
            collection_name=collection,
        )
        return FormalizationDeps(
            config=selected_config,
            engine=PolicyEngine(selected_config),
            provider_factory=lambda: self.provider_factory(
                "formalization-v1", selected_config, conn
            ),
            jobs=JobsRepo(conn),
            sessions=FormalizationSessionsRepo(conn),
            compiler_runs=CompilerRunsRepo(conn),
            scope=scope,
            project_id=self.project_id,
        )

    def collections_repo(self, conn: sqlite3.Connection) -> CollectionsRepo:
        return CollectionsRepo(conn)

    def lean_compiler(self) -> LeanCompiler:
        # S01 containment: real Lean execution is disabled by default until
        # S02B+S05+S06+S07 pass. This gate precedes the project-dir check so the
        # stronger refusal is not masked by LeanProjectNotConfigured. Test fakes
        # bypass deps.lean_compiler() entirely (they inject FakeLeanCompiler).
        assert_real_lean_allowed(self.config)
        project_dir = self.config.formalization.lean_project_dir
        if project_dir is None:
            raise FormalizationError(
                "formalization.lean_project_dir must point to the owner-provisioned Lake project"
            )
        return SubprocessLeanCompiler(
            LeanSandboxSettings.from_config(self.config.formalization, project_dir)
        )
