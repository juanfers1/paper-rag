"""Typer CLI. This is the only layer that renders user-facing output."""

from __future__ import annotations

import functools
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Annotated, Any, Literal, cast

import typer
import yaml
from rich.console import Console
from rich.table import Table

from paper_rag import storage
from paper_rag.cards import CARD_PROMPT_VERSION, CardDeps, extract_cards
from paper_rag.collection_scope import resolve_collection_scope
from paper_rag.config import AppConfig, load_env, missing_provider_secrets
from paper_rag.core import (
    AbstentionAnswer,
    AskDeps,
    Embedder,
    SentenceTransformerEmbedder,
    VectorStore,
    ask,
    chunk_paper,
    ingest_pdf,
)
from paper_rag.db import (
    CollectionsRepo,
    CompilerRunsRepo,
    Database,
    EvaluationExamplesRepo,
    EvaluationRunsRepo,
    FormalizationSessionsRepo,
    JobsRepo,
    ProofUnitsRepo,
    ProviderCallsRepo,
    SocraticSessionsRepo,
    SocraticTurnsRepo,
    SourceDocumentsRepo,
    TechniqueCardsRepo,
    ensure_bootstrap,
)
from paper_rag.domain.capabilities import (
    assert_pdf_ingestion_allowed,
    assert_real_lean_allowed,
)
from paper_rag.errors import (
    ConfigError,
    EvalError,
    FormalizationError,
    PaperRagError,
    SocraticError,
)
from paper_rag.eval import (
    FusionEvalDeps,
    MigrationDeps,
    SocraticEvalDeps,
    export_blind,
    import_dataset,
    import_scores,
    migrate_golden_to_proof_ids,
    render_comparison,
    render_report,
    run_model_output,
    run_retrieval_baseline,
    run_retrieval_fusion,
    run_socratic_hints,
)
from paper_rag.formalization import (
    DockerOciExecutionBackend,
    FormalizationDeps,
    FormalizationStep,
    LeanCompiler,
    NormalizedInterpretation,
    OciLeanCompiler,
    OciLeanSettings,
    confirm_interpretation,
    elaborate_statement,
    generate_statement,
    render_formalization_report,
    start_formalization,
)
from paper_rag.policy import PolicyEngine
from paper_rag.providers import (
    LLMProvider,
    ProviderRegistry,
    build_provider_clients,
    provider_clients_cache_key,
)
from paper_rag.retrieval import (
    STATEMENTS_COLLECTION,
    TECHNIQUE_CARDS_COLLECTION,
    ChunkFtsIndex,
    EmbeddingIndex,
    FusionDeps,
    LexicalSignal,
    ScopeResyncReport,
    StatementSignal,
    SyncDeps,
    SyncReport,
    TechniqueSignal,
    rebuild_lexical_index,
    render_gate_calibration,
    resync_derived_indexes,
    scope_resync_report,
    sync_statement_index,
    sync_technique_index,
)
from paper_rag.segmentation import (
    SEGMENT_PROMPT_VERSION,
    ReviewDeps,
    SegmentDeps,
    export_review,
    import_review,
    run_segmentation,
)
from paper_rag.socratic import (
    HINT_PROMPT_VERSION,
    HintLevel,
    HintTurn,
    SocraticDeps,
    list_hint_turns,
    mark_unblocked,
    render_socratic_report,
    request_hint,
    start_session,
)

app = typer.Typer(no_args_is_help=True, help="Local, traceable RAG over research papers.")
db_app = typer.Typer(no_args_is_help=True, help="SQLite schema and bootstrap commands.")
config_app = typer.Typer(no_args_is_help=True, help="Configuration validation.")
providers_app = typer.Typer(no_args_is_help=True, help="Provider configuration validation.")
eval_app = typer.Typer(no_args_is_help=True, help="Golden-set evaluation harness.")
segment_app = typer.Typer(no_args_is_help=True, help="ProofUnit segmentation and review.")
cards_app = typer.Typer(no_args_is_help=True, help="Technique-card extraction.")
golden_app = typer.Typer(no_args_is_help=True, help="Golden-set migration tools.")
index_app = typer.Typer(no_args_is_help=True, help="Derived retrieval index maintenance.")
socratic_app = typer.Typer(no_args_is_help=True, help="Grounded N1-N4 Socratic tutoring.")
formalize_app = typer.Typer(no_args_is_help=True, help="Lean statement formalization.")
storage_app = typer.Typer(no_args_is_help=True, help="Local storage permissions (S02B).")
app.add_typer(db_app, name="db")
app.add_typer(config_app, name="config")
app.add_typer(providers_app, name="providers")
app.add_typer(eval_app, name="eval")
app.add_typer(segment_app, name="segment")
app.add_typer(cards_app, name="cards")
app.add_typer(golden_app, name="golden")
app.add_typer(index_app, name="index")
app.add_typer(socratic_app, name="socratic")
app.add_typer(formalize_app, name="formalize")
app.add_typer(storage_app, name="storage")
console = Console()
# S02B storage warnings go to stderr so they never disturb parseable stdout.
err_console = Console(stderr=True)


def _app_owned_storage_entries(
    config: AppConfig,
    config_root: Path,
) -> tuple[list[Path], list[Path]]:
    """Existing relative-config storage entries; absolute YAML paths are external."""
    return storage.configured_app_owned_entries(config, config_root)


def cli_errors[F: Callable[..., Any]](function: F) -> F:
    """Render domain errors without tracebacks; unexpected exceptions still surface."""

    @functools.wraps(function)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return function(*args, **kwargs)
        except PaperRagError as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(code=1) from exc

    return wrapped  # type: ignore[return-value]


@dataclass
class Runtime:
    config_path: Path
    # S02B: the storage commands themselves must run against unsafe storage
    # (they are the remediation), so they may bypass the startup audit.
    skip_storage_audit: bool = field(default=False, init=False)
    _config: AppConfig | None = field(default=None, init=False)
    _env: dict[str, str] | None = field(default=None, init=False)
    _database: Database | None = field(default=None, init=False)
    _applied_migrations: list[str] = field(default_factory=list, init=False)
    _ids: dict[str, str] | None = field(default=None, init=False)
    _embedder: Embedder | None = field(default=None, init=False)
    _store: VectorStore | None = field(default=None, init=False)
    _statements_index: EmbeddingIndex | None = field(default=None, init=False)
    _cards_index: EmbeddingIndex | None = field(default=None, init=False)
    _provider_clients: dict[str, dict[str, LLMProvider]] = field(default_factory=dict, init=False)
    _provider_clients_lock: Lock = field(default_factory=Lock, init=False)

    @property
    def config(self) -> AppConfig:
        if self._config is None:
            loaded = AppConfig.load(self.config_path, self.env)
            if not self.skip_storage_audit:
                self._audit_storage(loaded)
            self._config = loaded
        return self._config

    def _audit_storage(self, config: AppConfig) -> None:
        """S02B: refuse unsafe local storage; warn (stderr, once) on loose modes."""
        dirs, files = _app_owned_storage_entries(config, self.config_path.parent)
        findings = storage.audit(dirs + files)
        refusals = [f.render() for f in findings if f.severity == "refuse"]
        if refusals:
            raise ConfigError("unsafe local storage: " + "; ".join(refusals))
        for finding in findings:
            err_console.print(f"[yellow]storage warning:[/yellow] {finding.render()}")

    @property
    def env(self) -> dict[str, str]:
        if self._env is None:
            self._env = load_env(self.config_path.parent / ".env")
        return self._env

    @property
    def database(self) -> Database:
        if self._database is None:
            self._database = Database(
                self.config.resolved_paths.db,
                private_parent=not self.config.path_is_external("db"),
            )
            self._applied_migrations = self._database.migrate()
        return self._database

    @property
    def applied_migrations(self) -> list[str]:
        _ = self.database
        return list(self._applied_migrations)

    @property
    def ids(self) -> dict[str, str]:
        if self._ids is None:
            self._ids = ensure_bootstrap(self.database.connect(), self.config)
        return self._ids

    @property
    def embedder(self) -> Embedder:
        if self._embedder is None:
            self._embedder = _make_embedder(self.config.retrieval.embedder)
        return self._embedder

    @property
    def store(self) -> VectorStore:
        if self._store is None:
            self._store = VectorStore(
                self.config.resolved_paths.chroma,
                self.embedder,
                fts=ChunkFtsIndex(self.database.connect()),
                private_parent=not self.config.path_is_external("chroma"),
            )
        return self._store

    @property
    def statements_index(self) -> EmbeddingIndex:
        if self._statements_index is None:
            self._statements_index = EmbeddingIndex(
                self.config.resolved_paths.chroma,
                self.embedder,
                STATEMENTS_COLLECTION,
                private_parent=not self.config.path_is_external("chroma"),
            )
        return self._statements_index

    @property
    def cards_index(self) -> EmbeddingIndex:
        if self._cards_index is None:
            self._cards_index = EmbeddingIndex(
                self.config.resolved_paths.chroma,
                self.embedder,
                TECHNIQUE_CARDS_COLLECTION,
                private_parent=not self.config.path_is_external("chroma"),
            )
        return self._cards_index

    def registry(
        self,
        prompt_version: str = "v1",
        *,
        config: AppConfig | None = None,
    ) -> ProviderRegistry:
        selected_config = config or self.config
        clients = self.provider_clients(selected_config)
        connection = self.database.connect()
        return ProviderRegistry(
            selected_config,
            JobsRepo(connection),
            ProviderCallsRepo(connection),
            clients,
            project_id=self.ids["project_id"],
            prompt_version=prompt_version,
            secret_values=[
                self.env.get(selected_config.api_key_env_for(name), "")
                for name in selected_config.providers
            ],
        )

    def provider_clients(self, config: AppConfig | None = None) -> dict[str, LLMProvider]:
        """Return the process-lifetime SDK clients/pools for an exact config hash."""
        selected_config = config or self.config
        key = provider_clients_cache_key(selected_config)
        with self._provider_clients_lock:
            clients = self._provider_clients.get(key)
            if clients is None:
                clients = build_provider_clients(selected_config, self.env)
                self._provider_clients[key] = clients
            return clients


def _make_embedder(model_name: str) -> Embedder:
    return SentenceTransformerEmbedder(model_name)


def _runtime(ctx: typer.Context) -> Runtime:
    runtime = ctx.find_root().obj
    if not isinstance(runtime, Runtime):
        raise ConfigError("CLI runtime was not initialized")
    return runtime


@app.callback()
def main(
    ctx: typer.Context,
    config_path: Annotated[
        Path,
        typer.Option("--config", help="Path to the non-secret YAML configuration."),
    ] = Path("config.yaml"),
) -> None:
    resolved = config_path.expanduser().resolve()
    if not resolved.exists():
        # S02B: the default is CWD-relative; a missing config must fail loudly
        # here instead of any command lazily bootstrapping a fresh data tree.
        err_console.print(
            f"[red]Error:[/red] config file not found: {resolved} "
            "(pass --config /path/to/config.yaml)"
        )
        raise typer.Exit(code=2)
    ctx.obj = Runtime(resolved)


@db_app.command("migrate")
@cli_errors
def db_migrate(ctx: typer.Context) -> None:
    runtime = _runtime(ctx)
    newly = runtime.applied_migrations
    _ = runtime.ids
    if newly:
        console.print(f"Applied migrations: {', '.join(newly)}")
    else:
        console.print("Database is up to date.")
    console.print(f"Database: {runtime.database.path}")


def _storage_entries(runtime: Runtime) -> tuple[list[Path], list[Path]]:
    return _app_owned_storage_entries(runtime.config, runtime.config_path.parent)


@storage_app.command("audit")
@cli_errors
def storage_audit(ctx: typer.Context) -> None:
    """Report unsafe modes/ownership on app-owned storage (stat only)."""
    runtime = _runtime(ctx)
    runtime.skip_storage_audit = True
    dirs, files = _storage_entries(runtime)
    findings = storage.audit(dirs + files)
    for finding in findings:
        console.print(f"{finding.severity}: {finding.render()}")
    if not findings:
        console.print("storage audit clean")
    if any(f.severity == "refuse" for f in findings):
        raise typer.Exit(code=1)


@storage_app.command("migrate-permissions")
@cli_errors
def storage_migrate_permissions(
    ctx: typer.Context,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Report without changing modes.")
    ] = False,
) -> None:
    """Tighten app-owned dirs to 0700 and files to 0600; external paths untouched."""
    runtime = _runtime(ctx)
    runtime.skip_storage_audit = True
    dirs, files = _storage_entries(runtime)
    report = storage.tighten(dirs, files, dry_run=dry_run)
    for line in report:
        console.print(line)
    if not report:
        console.print("storage permissions already private")


@config_app.command("validate")
@cli_errors
def config_validate(ctx: typer.Context) -> None:
    runtime = _runtime(ctx)
    missing = missing_provider_secrets(runtime.config, runtime.env)
    if missing:
        raise ConfigError(f"missing required secret variables: {', '.join(missing)}")
    console.print(f"Configuration valid. hash={runtime.config.config_hash}")


@providers_app.command("validate")
@cli_errors
def providers_validate(
    ctx: typer.Context,
    remote: Annotated[
        bool,
        typer.Option("--remote", help="Also attempt optional remote model-catalog validation."),
    ] = False,
) -> None:
    runtime = _runtime(ctx)
    missing = missing_provider_secrets(runtime.config, runtime.env)
    if missing:
        raise ConfigError(f"missing required secret variables: {', '.join(missing)}")
    clients = build_provider_clients(runtime.config, runtime.env)
    console.print(f"Constructed {len(clients)} configured provider client(s).")
    if remote:
        console.print(
            "[yellow]Remote catalog checks are provider-dependent; client construction "
            "succeeded and endpoints without model listing are tolerated.[/yellow]"
        )


def _collection_id(runtime: Runtime, collection: str) -> str:
    _ = runtime.ids
    row = CollectionsRepo(runtime.database.connect()).get_by_name(collection)
    if row is None:
        raise ConfigError(f"unknown collection '{collection}'")
    return str(row["id"])


def _add_one(runtime: Runtime, path: Path, collection: str) -> tuple[int, int, str]:
    # S01 containment: refuse untrusted PDF ingestion before any parser invocation.
    assert_pdf_ingestion_allowed(runtime.config)
    paper = ingest_pdf(path)
    chunks = chunk_paper(paper, runtime.config.chunking)
    report = runtime.store.add_chunks(chunks)
    SourceDocumentsRepo(runtime.database.connect()).upsert(
        collection_id=_collection_id(runtime, collection),
        external_id=paper.id,
        title=paper.title,
        content_hash=paper.content_hash,
        metadata={
            "authors": paper.authors,
            "source_path": str(paper.source_path),
            "num_chunks": len(chunks),
            "page_count": paper.page_count,
        },
    )
    return report.added, report.existing, paper.id


@app.command("add-pdf")
@cli_errors
def add_pdf(
    ctx: typer.Context,
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    collection: Annotated[str, typer.Option("--collection")] = "default",
) -> None:
    added, existing, paper_id = _add_one(_runtime(ctx), path, collection)
    console.print(f"paper={paper_id} added_chunks={added} existing_chunks={existing}")


@app.command("add-pdfs-dir")
@cli_errors
def add_pdfs_dir(
    ctx: typer.Context,
    directory: Annotated[Path | None, typer.Argument()] = None,
    collection: Annotated[str, typer.Option("--collection")] = "default",
) -> None:
    runtime = _runtime(ctx)
    root = directory or runtime.config.resolved_paths.raw_pdfs
    if not root.is_dir():
        raise ConfigError(f"PDF directory not found: {root}")
    paths = sorted(path for path in root.iterdir() if path.suffix.lower() == ".pdf")
    if not paths:
        raise ConfigError(f"no PDF files found in: {root}")
    added_total = 0
    existing_total = 0
    for path in paths:
        added, existing, paper_id = _add_one(runtime, path, collection)
        added_total += added
        existing_total += existing
        console.print(f"{path.name}: paper={paper_id} added={added} existing={existing}")
    console.print(
        f"Indexed {len(paths)} PDF(s); added_chunks={added_total} existing_chunks={existing_total}"
    )


@app.command("list-papers")
@cli_errors
def list_papers(ctx: typer.Context) -> None:
    papers = _runtime(ctx).store.list_papers()
    table = Table("Paper ID", "Title", "Authors", "Chunks")
    for paper in papers:
        table.add_row(
            paper.paper_id,
            paper.title,
            ", ".join(paper.authors),
            str(paper.chunks),
        )
    console.print(table)
    console.print(f"{len(papers)} paper(s)")


def _sync_deps(runtime: Runtime) -> SyncDeps:
    connection = runtime.database.connect()
    return SyncDeps(
        conn=connection,
        store=runtime.store,
        proof_units=ProofUnitsRepo(connection),
        cards=TechniqueCardsRepo(connection),
        statements_index=runtime.statements_index,
        cards_index=runtime.cards_index,
        source_documents=SourceDocumentsRepo(connection),
    )


def _fusion_deps(runtime: Runtime, *, top_k: int | None = None) -> FusionDeps:
    connection = runtime.database.connect()
    proof_units = ProofUnitsRepo(connection)
    retrieval_config = runtime.config.retrieval.model_copy(
        update={"top_k": top_k or runtime.config.retrieval.top_k}
    )
    return FusionDeps(
        config=retrieval_config,
        signals={
            "statement": StatementSignal(runtime.statements_index, proof_units),
            "technique": TechniqueSignal(
                runtime.cards_index,
                TechniqueCardsRepo(connection),
                proof_units,
            ),
            "lexical": LexicalSignal(ChunkFtsIndex(connection)),
        },
        proof_units=proof_units,
    )


def _render_sync_report(name: str, report: SyncReport) -> None:
    console.print(
        f"{name}: added={report.added} updated={report.updated} "
        f"removed={report.removed} total={report.total}"
    )


@index_app.command("rebuild-lexical")
@cli_errors
def index_rebuild_lexical(ctx: typer.Context) -> None:
    _render_sync_report(
        "lexical",
        rebuild_lexical_index(deps=_sync_deps(_runtime(ctx))),
    )


@index_app.command("sync-statements")
@cli_errors
def index_sync_statements(ctx: typer.Context) -> None:
    _render_sync_report(
        "statements",
        sync_statement_index(deps=_sync_deps(_runtime(ctx))),
    )


@index_app.command("sync-techniques")
@cli_errors
def index_sync_techniques(ctx: typer.Context) -> None:
    _render_sync_report(
        "techniques",
        sync_technique_index(deps=_sync_deps(_runtime(ctx))),
    )


def _render_scope_resync_report(report: ScopeResyncReport) -> None:
    console.print(
        f"resync-scope: added={report.added} updated={report.updated} "
        f"removed={report.removed} quarantined={report.quarantined} total={report.total}"
    )
    for candidate in report.candidates:
        if candidate.action == "quarantine":
            console.print(f"  quarantined {candidate.id}: {candidate.reason}")


@index_app.command("resync-scope")
@cli_errors
def index_resync_scope(
    ctx: typer.Context,
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Print the compatibility report without writing to statements/technique_cards_idx.",
    ),
) -> None:
    """Scoped, idempotent resync of the statements/technique_cards_idx derived indexes (S03).

    Adds paper/source identity metadata and quarantines candidates whose identity does not
    resolve against canonical source_documents rows. --dry-run never writes; running it before
    a real resync produces the required compatibility report (ADR-042).
    """
    deps = _sync_deps(_runtime(ctx))
    report = scope_resync_report(deps=deps) if dry_run else resync_derived_indexes(deps=deps)
    _render_scope_resync_report(report)


@app.command("ask")
@cli_errors
def ask_command(
    ctx: typer.Context,
    question: Annotated[str, typer.Argument()],
    collection: Annotated[str, typer.Option("--collection")] = "default",
    top_k: Annotated[int | None, typer.Option("--top-k", min=1)] = None,
    prompt_version: Annotated[str, typer.Option("--prompt-version")] = "ask-v1",
    mode: Annotated[str | None, typer.Option("--mode", help="baseline or fusion")] = None,
) -> None:
    runtime = _runtime(ctx)
    selected_mode_value = mode or runtime.config.retrieval.mode
    if selected_mode_value not in {"baseline", "fusion"}:
        raise EvalError("--mode must be baseline or fusion")
    selected_mode = cast(Literal["baseline", "fusion"], selected_mode_value)
    connection = runtime.database.connect()
    scope = resolve_collection_scope(
        connection,
        project_id=runtime.ids["project_id"],
        collection_name=collection,
    )
    result = ask(
        question,
        deps=AskDeps(
            store=runtime.store,
            engine=PolicyEngine(runtime.config),
            providers=None,
            scope=scope,
            connection=connection,
            top_k=top_k or runtime.config.retrieval.top_k,
            mode=selected_mode,
            fusion=(_fusion_deps(runtime, top_k=top_k) if selected_mode == "fusion" else None),
            provider_factory=lambda: runtime.registry(prompt_version=prompt_version),
            jobs=JobsRepo(connection),
            prompt_version=prompt_version,
        ),
    )
    console.print(result.text)
    if result.sources:
        console.print("\nSources:")
        for source in result.sources:
            console.print(
                f"- {source.title} ({', '.join(source.authors) or 'unknown authors'}) "
                f"[{source.paper_id}]"
            )
    if isinstance(result, AbstentionAnswer):
        console.print(f"\ngate={result.gate_decision}")
        console.print(f"\njob_id={result.job_id} provider_call=skipped")
    else:
        console.print(
            f"\nrecord_id={result.record_id} requested={result.requested_model_id} "
            f"effective={result.effective_model_id}"
        )


def _hint_level(value: str) -> HintLevel:
    normalized = value.strip().upper()
    if normalized.startswith("N"):
        normalized = normalized[1:]
    if normalized not in {"1", "2", "3", "4"}:
        raise SocraticError(f"hint level must be N1, N2, N3, or N4; got {value!r}")
    return cast(HintLevel, int(normalized))


def _hint_levels(value: str | None) -> list[HintLevel] | None:
    if value is None:
        return None
    parts = [part.strip() for part in value.split(",")]
    if not parts or any(not part for part in parts):
        raise EvalError("--levels must be a comma-separated list such as 1,2,3")
    levels = [_hint_level(part) for part in parts]
    if len(levels) != len(set(levels)):
        raise EvalError("--levels must not contain duplicates")
    return levels


def _config_with_session_cap(runtime: Runtime, cap: float | None) -> AppConfig:
    if cap is None:
        return runtime.config
    values = runtime.config.model_dump(mode="python")
    values["socratic"]["max_cost_per_session_usd"] = cap
    return AppConfig.model_validate(values)


def _socratic_deps(
    runtime: Runtime,
    *,
    collection: str | None = "default",
    max_cost_per_session_usd: float | None = None,
) -> SocraticDeps:
    selected_config = _config_with_session_cap(runtime, max_cost_per_session_usd)
    if not collection:
        raise ConfigError("Socratic retrieval requires an explicit collection")
    if collection != "default" and collection not in selected_config.collections:
        raise ConfigError(f"unknown configured collection '{collection}'")
    connection = runtime.database.connect()
    scope = resolve_collection_scope(
        connection,
        project_id=runtime.ids["project_id"],
        collection_name=collection,
    )
    return SocraticDeps(
        config=selected_config,
        engine=PolicyEngine(selected_config),
        provider_factory=lambda: runtime.registry(
            prompt_version=HINT_PROMPT_VERSION,
            config=selected_config,
        ),
        fusion=_fusion_deps(runtime),
        jobs=JobsRepo(connection),
        sessions=SocraticSessionsRepo(connection),
        turns=SocraticTurnsRepo(connection),
        proof_units=ProofUnitsRepo(connection),
        cards=TechniqueCardsRepo(connection),
        scope=scope,
        connection=connection,
        project_id=runtime.ids["project_id"],
    )


def _render_hint_turn(turn: HintTurn) -> None:
    text = turn.hint_text if turn.hint_text is not None else turn.refusal
    label = "hint" if turn.hint_text is not None else "withheld/refused"
    console.print(f"N{turn.level} {label}: {text}")
    checks = ",".join(violation.check for violation in turn.guard.violations) or "none"
    context = ",".join(turn.context_ids) or "none"
    console.print(
        f"job_id={turn.job_id} guard_passed={turn.guard.passed} "
        f"guard_checks={checks} context_ids={context}"
    )


@socratic_app.command("start")
@cli_errors
def socratic_start(
    ctx: typer.Context,
    statement: Annotated[str, typer.Argument(help="The theorem or proof goal.")],
    progress: Annotated[
        str,
        typer.Option("--progress", help="Proof progress already made by the user."),
    ] = "",
    collection: Annotated[str, typer.Option("--collection")] = "default",
    max_cost_per_session_usd: Annotated[
        float | None,
        typer.Option(
            "--max-cost-per-session-usd",
            min=0.000001,
            help="Override the configured cost cap for this command/session step.",
        ),
    ] = None,
) -> None:
    started = start_session(
        statement,
        progress,
        deps=_socratic_deps(
            _runtime(ctx),
            collection=collection,
            max_cost_per_session_usd=max_cost_per_session_usd,
        ),
    )
    console.print(f"Session: {started.session_id}")
    mode = "grounded" if started.grounded else "ungrounded"
    console.print(f"Grounding: {mode}; gate={started.gate.reason}")
    if started.first_turn is not None:
        _render_hint_turn(started.first_turn)


@socratic_app.command("hint")
@cli_errors
def socratic_hint(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    level: Annotated[
        str | None,
        typer.Option("--level", help="N1-N4; omitted means the next allowed level."),
    ] = None,
    max_cost_per_session_usd: Annotated[
        float | None,
        typer.Option(
            "--max-cost-per-session-usd",
            min=0.000001,
            help="Override the configured cost cap for this command/session step.",
        ),
    ] = None,
) -> None:
    runtime = _runtime(ctx)
    session = SocraticSessionsRepo(runtime.database.connect()).get(session_id)
    if session is None:
        raise SocraticError(f"Socratic session not found: {session_id}")
    turn = request_hint(
        session_id,
        deps=_socratic_deps(
            runtime,
            collection=(str(session["collection"]) if session["collection"] is not None else None),
            max_cost_per_session_usd=max_cost_per_session_usd,
        ),
        level=_hint_level(level) if level is not None else None,
    )
    _render_hint_turn(turn)


@socratic_app.command("unblocked")
@cli_errors
def socratic_unblocked(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    level: Annotated[str, typer.Option("--level", help="The displayed N1-N4 unlock level.")],
    note: Annotated[str | None, typer.Option("--note")] = None,
) -> None:
    runtime = _runtime(ctx)
    session = SocraticSessionsRepo(runtime.database.connect()).get(session_id)
    if session is None:
        raise SocraticError(f"Socratic session not found: {session_id}")
    parsed_level = _hint_level(level)
    mark_unblocked(
        session_id,
        parsed_level,
        deps=_socratic_deps(
            runtime,
            collection=(str(session["collection"]) if session["collection"] is not None else None),
        ),
        note=note,
    )
    console.print(f"Session {session_id} marked unblocked at N{parsed_level}.")


@socratic_app.command("show")
@cli_errors
def socratic_show(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
) -> None:
    runtime = _runtime(ctx)
    connection = runtime.database.connect()
    sessions = SocraticSessionsRepo(connection)
    turns = SocraticTurnsRepo(connection)
    jobs = JobsRepo(connection)
    session = sessions.get(session_id)
    if session is None:
        raise SocraticError(f"Socratic session not found: {session_id}")
    unlock = f"N{session['unlock_level']}" if session["unlock_level"] is not None else "none"
    console.print(f"Session: {session_id}")
    console.print(
        f"Status: {session['status']}; collection={session['collection'] or 'default'}; "
        f"unlock_level={unlock}"
    )
    console.print(f"Statement: {session['statement']}")
    console.print(f"Progress: {session['user_progress'] or '(none)'}")
    history = list_hint_turns(session_id, sessions=sessions, turns=turns, jobs=jobs)
    if not history:
        console.print("No hint turns.")
    for turn in history:
        _render_hint_turn(turn)


@socratic_app.command("list")
@cli_errors
def socratic_list(ctx: typer.Context) -> None:
    runtime = _runtime(ctx)
    connection = runtime.database.connect()
    sessions = SocraticSessionsRepo(connection)
    turns = SocraticTurnsRepo(connection)
    rows = sessions.list_all(project_id=runtime.ids["project_id"])
    table = Table("Session", "Status", "Collection", "Turns", "Unlock")
    for row in rows:
        session_id = str(row["id"])
        table.add_row(
            session_id,
            str(row["status"]),
            str(row["collection"] or "default"),
            str(len(turns.list_for_session(session_id))),
            f"N{row['unlock_level']}" if row["unlock_level"] is not None else "",
        )
    console.print(table)
    console.print(f"{len(rows)} Socratic session(s)")


@socratic_app.command("report")
@cli_errors
def socratic_report(
    ctx: typer.Context,
    output: Annotated[Path | None, typer.Option("--output")] = None,
) -> None:
    runtime = _runtime(ctx)
    connection = runtime.database.connect()
    report = render_socratic_report(
        sessions=SocraticSessionsRepo(connection),
        turns=SocraticTurnsRepo(connection),
        calls=ProviderCallsRepo(connection),
    )
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        storage.write_private_text(output, report, private_parent=False)
        console.print(f"Wrote Socratic report: {output}")
    console.print(report)


def _formalization_config(runtime: Runtime) -> AppConfig:
    configured = runtime.config.formalization.lean_project_dir
    resolved = runtime.config.resolved_lean_project_dir
    if resolved == configured:
        return runtime.config
    return runtime.config.model_copy(
        update={
            "formalization": runtime.config.formalization.model_copy(
                update={"lean_project_dir": resolved}
            )
        }
    )


def _formalization_deps(
    runtime: Runtime,
    *,
    collection: str | None = "default",
) -> FormalizationDeps:
    selected_config = _formalization_config(runtime)
    if not collection:
        raise ConfigError("formalization requires an explicit collection")
    if collection != "default" and collection not in selected_config.collections:
        raise ConfigError(f"unknown configured collection '{collection}'")
    connection = runtime.database.connect()
    scope = resolve_collection_scope(
        connection,
        project_id=runtime.ids["project_id"],
        collection_name=collection,
    )
    return FormalizationDeps(
        config=selected_config,
        engine=PolicyEngine(selected_config),
        provider_factory=lambda: runtime.registry(
            prompt_version="formalization-v1",
            config=selected_config,
        ),
        jobs=JobsRepo(connection),
        sessions=FormalizationSessionsRepo(connection),
        compiler_runs=CompilerRunsRepo(connection),
        scope=scope,
        project_id=runtime.ids["project_id"],
    )


def _formalization_session(runtime: Runtime, session_id: str) -> sqlite3.Row:
    session = FormalizationSessionsRepo(runtime.database.connect()).get(session_id)
    if session is None:
        raise FormalizationError(f"formalization session not found: {session_id}")
    return session


def _formalization_deps_for_session(runtime: Runtime, session_id: str) -> FormalizationDeps:
    session = _formalization_session(runtime, session_id)
    collection = str(session["collection"]) if session["collection"] is not None else None
    return _formalization_deps(runtime, collection=collection)


def _lean_compiler(config: AppConfig) -> LeanCompiler:
    # S01 remains the explicit enable gate. There is no host-process fallback (ADR-053).
    assert_real_lean_allowed(config)
    project_dir = config.formalization.lean_project_dir
    if project_dir is None:
        raise FormalizationError(
            "formalization.lean_project_dir must point to the owner-provisioned Lake project"
        )
    settings = OciLeanSettings.from_config(config.formalization, project_dir)
    return OciLeanCompiler(
        settings,
        backend=DockerOciExecutionBackend(runtime=settings.runtime),
    )


def _load_interpretation_edit(path: Path) -> NormalizedInterpretation:
    try:
        return NormalizedInterpretation.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FormalizationError(f"could not load interpretation edit {path}: {exc}") from exc


def _render_formalization_step(step: FormalizationStep) -> None:
    console.print(f"Session: {step.session_id}")
    console.print(f"Status: {step.status.value}")
    if step.job_id is not None:
        console.print(f"Job: {step.job_id}")
    if step.interpretation is not None:
        console.print("Interpretation:")
        console.print(step.interpretation.model_dump_json(indent=2), markup=False)
    if step.generated_statement is not None:
        console.print("Lean statement:")
        console.print(step.generated_statement.lean_source, markup=False)
    if step.error_code is not None:
        console.print(f"Failure: {step.error_code}: {step.error_message}")


@formalize_app.command("start")
@cli_errors
def formalize_start(
    ctx: typer.Context,
    statement: Annotated[str, typer.Argument(help="The informal mathematical statement.")],
    collection: Annotated[str, typer.Option("--collection")] = "default",
) -> None:
    runtime = _runtime(ctx)
    step = start_formalization(
        statement,
        deps=_formalization_deps(runtime, collection=collection),
    )
    _render_formalization_step(step)


@formalize_app.command("confirm")
@cli_errors
def formalize_confirm(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
    edit: Annotated[
        Path | None,
        typer.Option(
            "--edit",
            exists=True,
            dir_okay=False,
            readable=True,
            help="JSON file containing the human-edited normalized interpretation.",
        ),
    ] = None,
) -> None:
    runtime = _runtime(ctx)
    step = confirm_interpretation(
        session_id,
        deps=_formalization_deps_for_session(runtime, session_id),
        edited=_load_interpretation_edit(edit) if edit is not None else None,
    )
    _render_formalization_step(step)


@formalize_app.command("generate")
@cli_errors
def formalize_generate(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
) -> None:
    runtime = _runtime(ctx)
    step = generate_statement(
        session_id,
        deps=_formalization_deps_for_session(runtime, session_id),
    )
    _render_formalization_step(step)


@formalize_app.command("elaborate")
@cli_errors
def formalize_elaborate(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
) -> None:
    runtime = _runtime(ctx)
    deps = _formalization_deps_for_session(runtime, session_id)
    step = elaborate_statement(
        session_id,
        deps=deps,
        compiler=_lean_compiler(deps.config),
    )
    _render_formalization_step(step)


@formalize_app.command("show")
@cli_errors
def formalize_show(
    ctx: typer.Context,
    session_id: Annotated[str, typer.Argument()],
) -> None:
    runtime = _runtime(ctx)
    session = _formalization_session(runtime, session_id)
    console.print(f"Session: {session_id}")
    console.print(f"Status: {session['status']}; collection={session['collection'] or 'default'}")
    console.print(f"Statement: {session['statement_text']}")
    if session["interpretation_json"] is not None:
        interpretation = NormalizedInterpretation.model_validate_json(
            session["interpretation_json"]
        )
        console.print("Interpretation:")
        console.print(interpretation.model_dump_json(indent=2), markup=False)
    if session["generated_statement_json"] is not None:
        generated = json.loads(session["generated_statement_json"])
        console.print("Lean statement:")
        console.print(str(generated["lean_source"]), markup=False)
    if session["toolchain_id"] is not None:
        console.print(f"Toolchain: {session['toolchain_id']}")
    if session["error_code"] is not None:
        console.print(f"Failure: {session['error_code']}: {session['error_message']}")

    runs = CompilerRunsRepo(runtime.database.connect()).list_for_session(session_id)
    if not runs:
        console.print("Compiler runs: none")
        return
    table = Table("Run", "Job", "Exit", "Timeout", "Target", "Duration ms")
    for run in runs:
        table.add_row(
            str(run["id"]),
            str(run["job_id"]),
            str(run["exit_code"]),
            "yes" if run["timed_out"] else "no",
            "yes" if run["target_declaration_exists"] else "no",
            str(run["duration_ms"]),
        )
    console.print(table)


@formalize_app.command("report")
@cli_errors
def formalize_report(
    ctx: typer.Context,
    output: Annotated[Path | None, typer.Option("--output")] = None,
) -> None:
    runtime = _runtime(ctx)
    connection = runtime.database.connect()
    report = render_formalization_report(
        sessions=FormalizationSessionsRepo(connection),
        jobs=JobsRepo(connection),
        compiler_runs=CompilerRunsRepo(connection),
    )
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        storage.write_private_text(output, report, private_parent=False)
        console.print(f"Wrote formalization report: {output}")
    console.print(report)


def _segment_deps(
    runtime: Runtime,
    *,
    collection: str | None,
    prompt_version: str,
) -> SegmentDeps:
    connection = runtime.database.connect()
    return SegmentDeps(
        config=runtime.config,
        engine=PolicyEngine(runtime.config),
        providers=runtime.registry(prompt_version=prompt_version),
        documents=SourceDocumentsRepo(connection),
        jobs=JobsRepo(connection),
        proof_units=ProofUnitsRepo(connection),
        collection=collection,
        prompt_version=prompt_version,
    )


@segment_app.command("run")
@cli_errors
def segment_run(
    ctx: typer.Context,
    paper_ids: Annotated[list[str] | None, typer.Argument()] = None,
    collection: Annotated[str | None, typer.Option("--collection")] = None,
    resume: Annotated[bool, typer.Option("--resume/--no-resume")] = True,
    prompt_version: Annotated[str, typer.Option("--prompt-version")] = SEGMENT_PROMPT_VERSION,
) -> None:
    runtime = _runtime(ctx)
    report = run_segmentation(
        paper_ids,
        deps=_segment_deps(
            runtime,
            collection=collection,
            prompt_version=prompt_version,
        ),
        resume=resume,
    )
    console.print(
        f"Segmentation status={report.status} requested={report.requested} "
        f"succeeded={report.succeeded} skipped={report.skipped} "
        f"failed={report.failed} paused={report.paused}"
    )


@segment_app.command("status")
@cli_errors
def segment_status(ctx: typer.Context) -> None:
    runtime = _runtime(ctx)
    connection = runtime.database.connect()
    jobs = JobsRepo(connection).list_for_task("segmentation")
    units = ProofUnitsRepo(connection)
    table = Table("Job", "Status", "Prompt", "Model", "Units")
    for job in jobs:
        table.add_row(
            str(job["id"]),
            str(job["status"]),
            str(job["prompt_version"]),
            str(job["effective_model_id"] or job["requested_model_id"] or ""),
            str(len(units.list_for_job(str(job["id"])))),
        )
    console.print(table)
    console.print(
        f"jobs={len(jobs)} proposed={units.count_by_status('proposed')} "
        f"validated={units.count_by_status('validated')} "
        f"rejected={units.count_by_status('rejected')}"
    )


@segment_app.command("export-review")
@cli_errors
def segment_export_review(
    ctx: typer.Context,
    output: Annotated[Path, typer.Option("--output")],
) -> None:
    runtime = _runtime(ctx)
    count = export_review(
        output,
        deps=ReviewDeps(
            config=runtime.config,
            proof_units=ProofUnitsRepo(runtime.database.connect()),
            documents=SourceDocumentsRepo(runtime.database.connect()),
            runs=EvaluationRunsRepo(runtime.database.connect()),
            repo_root=runtime.config_path.parent,
        ),
    )
    console.print(f"Exported {count} proposed ProofUnit(s) to {output}")


@segment_app.command("import-review")
@cli_errors
def segment_import_review(
    ctx: typer.Context,
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    threshold: Annotated[float, typer.Option("--threshold", min=0.0, max=1.0)] = 0.8,
) -> None:
    runtime = _runtime(ctx)
    report = import_review(
        path,
        deps=ReviewDeps(
            config=runtime.config,
            proof_units=ProofUnitsRepo(runtime.database.connect()),
            documents=SourceDocumentsRepo(runtime.database.connect()),
            runs=EvaluationRunsRepo(runtime.database.connect()),
            precision_threshold=threshold,
            repo_root=runtime.config_path.parent,
        ),
    )
    console.print(
        f"Reviewed={report.reviewed} validated={report.validated} "
        f"rejected={report.rejected} fixed={report.fixed} "
        f"precision={report.precision:.3f} eval_run={report.evaluation_run_id}"
    )


@cards_app.command("extract")
@cli_errors
def cards_extract(
    ctx: typer.Context,
    unit_ids: Annotated[list[str] | None, typer.Argument()] = None,
    collection: Annotated[str | None, typer.Option("--collection")] = None,
    resume: Annotated[bool, typer.Option("--resume/--no-resume")] = True,
    prompt_version: Annotated[str, typer.Option("--prompt-version")] = CARD_PROMPT_VERSION,
) -> None:
    runtime = _runtime(ctx)
    connection = runtime.database.connect()
    report = extract_cards(
        unit_ids,
        deps=CardDeps(
            config=runtime.config,
            engine=PolicyEngine(runtime.config),
            providers=runtime.registry(prompt_version=prompt_version),
            jobs=JobsRepo(connection),
            proof_units=ProofUnitsRepo(connection),
            cards=TechniqueCardsRepo(connection),
            collection=collection,
            prompt_version=prompt_version,
        ),
        resume=resume,
    )
    console.print(
        f"Cards status={report.status} requested={report.requested} "
        f"succeeded={report.succeeded} skipped={report.skipped} "
        f"failed={report.failed} paused={report.paused}"
    )


@golden_app.command("migrate")
@cli_errors
def golden_migrate(
    ctx: typer.Context,
    v0_path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    output: Annotated[Path, typer.Option("--output")],
) -> None:
    runtime = _runtime(ctx)
    report = migrate_golden_to_proof_ids(
        v0_path,
        output,
        deps=MigrationDeps(proof_units=ProofUnitsRepo(runtime.database.connect())),
    )
    console.print(
        f"Mapped={report.mapped} needs_annotation={report.needs_annotation} "
        f"carried_no_match={report.skipped_no_match_cases} output={output}"
    )


def _eval_repos(runtime: Runtime) -> tuple[EvaluationExamplesRepo, EvaluationRunsRepo]:
    connection = runtime.database.connect()
    return EvaluationExamplesRepo(connection), EvaluationRunsRepo(connection)


@eval_app.command("import")
@cli_errors
def eval_import(
    ctx: typer.Context,
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    dataset_id: Annotated[str | None, typer.Option("--dataset-id")] = None,
) -> None:
    runtime = _runtime(ctx)
    examples, _ = _eval_repos(runtime)
    report = import_dataset(
        path,
        dataset_id or path.stem,
        examples_repo=examples,
        documents_repo=SourceDocumentsRepo(runtime.database.connect()),
        proof_units_repo=ProofUnitsRepo(runtime.database.connect()),
    )
    console.print(
        f"Imported {report.dataset_name}-{report.dataset_version}: total={report.total} "
        f"inserted={report.inserted} unchanged={report.unchanged}"
    )


def _models_routing(path: Path) -> tuple[list[str], str | None]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise EvalError(f"could not load models config {path}: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("models"), list):
        raise EvalError(f"models config {path} must contain a 'models' list")
    models = [str(model) for model in raw["models"]]
    collection = raw.get("collection")
    if collection is not None and not isinstance(collection, str):
        raise EvalError(f"models config {path}: collection must be a string")
    return models, collection


@eval_app.command("run")
@cli_errors
def eval_run(
    ctx: typer.Context,
    dataset_id: Annotated[str, typer.Argument()],
    task: Annotated[str, typer.Option("--task")] = "retrieval-baseline",
    models_config: Annotated[Path | None, typer.Option("--models-config")] = None,
    split: Annotated[str, typer.Option("--split")] = "dev",
    collection: Annotated[str, typer.Option("--collection")] = "default",
    levels: Annotated[
        str | None,
        typer.Option("--levels", help="Comma-separated Socratic levels, for example 1,2,3."),
    ] = None,
) -> None:
    runtime = _runtime(ctx)
    examples, runs = _eval_repos(runtime)
    scope_connection = runtime.database.connect()
    scope = resolve_collection_scope(
        scope_connection,
        project_id=runtime.ids["project_id"],
        collection_name=collection,
    )
    if levels is not None and task != "socratic-hints":
        raise EvalError("--levels is only valid for task socratic-hints")
    if task == "retrieval-baseline":
        run_id = run_retrieval_baseline(
            dataset_id,
            store=runtime.store,
            examples_repo=examples,
            runs_repo=runs,
            config=runtime.config,
            scope=scope,
            split=split,
            repo_root=runtime.config_path.parent,
            proof_units_repo=ProofUnitsRepo(runtime.database.connect()),
        )
    elif task == "retrieval-fusion":
        run_id = run_retrieval_fusion(
            dataset_id,
            deps=FusionEvalDeps(
                fusion=_fusion_deps(runtime),
                examples_repo=examples,
                runs_repo=runs,
                config=runtime.config,
                scope=scope,
                split=split,
                repo_root=runtime.config_path.parent,
            ),
        )
    elif task == "model-output":
        if models_config is None:
            raise EvalError("--models-config is required for task model-output")
        model_ids, model_collection = _models_routing(models_config)
        if model_collection is not None and model_collection != collection:
            raise EvalError("models config collection must match --collection")
        run_id = run_model_output(
            dataset_id,
            model_ids=model_ids,
            examples_repo=examples,
            runs_repo=runs,
            config=runtime.config,
            engine=PolicyEngine(runtime.config),
            providers=runtime.registry(prompt_version="hint-v0"),
            scope=scope,
            connection=scope_connection,
            store=runtime.store,
            split=split,
            repo_root=runtime.config_path.parent,
        )
    elif task == "socratic-hints":
        if models_config is None:
            raise EvalError("--models-config is required for task socratic-hints")
        model_ids, model_collection = _models_routing(models_config)
        if model_collection is not None and model_collection != collection:
            raise EvalError("models config collection must match --collection")
        connection = runtime.database.connect()
        fusion = _fusion_deps(runtime)
        run_id = run_socratic_hints(
            dataset_id,
            model_ids,
            deps=SocraticEvalDeps(
                fusion=fusion,
                examples_repo=examples,
                runs_repo=runs,
                config=runtime.config,
                engine=PolicyEngine(runtime.config),
                provider_factory=lambda: runtime.registry(prompt_version=HINT_PROMPT_VERSION),
                proof_units=fusion.proof_units,
                cards=TechniqueCardsRepo(connection),
                scope=scope,
                connection=connection,
                split=split,
                repo_root=runtime.config_path.parent,
            ),
            levels=_hint_levels(levels),
        )
    else:
        raise EvalError(
            "--task must be retrieval-baseline, retrieval-fusion, model-output, or socratic-hints"
        )
    console.print(f"Evaluation run: {run_id}")


@eval_app.command("report")
@cli_errors
def eval_report(
    ctx: typer.Context,
    run_id: Annotated[int, typer.Argument()],
    output: Annotated[Path | None, typer.Option("--output")] = None,
) -> None:
    runtime = _runtime(ctx)
    _, runs = _eval_repos(runtime)
    report = render_report(run_id, runs_repo=runs)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        storage.write_private_text(output, report, private_parent=False)
        console.print(f"Wrote report: {output}")
    console.print(report)


@eval_app.command("compare")
@cli_errors
def eval_compare(
    ctx: typer.Context,
    run_ids: Annotated[list[int], typer.Argument()],
    output: Annotated[Path | None, typer.Option("--output")] = None,
) -> None:
    runtime = _runtime(ctx)
    _, runs = _eval_repos(runtime)
    report = render_comparison(run_ids, runs_repo=runs)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        storage.write_private_text(output, report, private_parent=False)
        console.print(f"Wrote comparison: {output}")
    console.print(report)


@eval_app.command("calibrate-gate")
@cli_errors
def eval_calibrate_gate(
    ctx: typer.Context,
    run_id: Annotated[int, typer.Argument()],
    output: Annotated[Path | None, typer.Option("--output")] = None,
) -> None:
    runtime = _runtime(ctx)
    _, runs = _eval_repos(runtime)
    report = render_gate_calibration(run_id, runs_repo=runs)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        storage.write_private_text(output, report, private_parent=False)
        console.print(f"Wrote gate calibration: {output}")
    console.print(report)


@eval_app.command("export-blind")
@cli_errors
def eval_export_blind(
    ctx: typer.Context,
    run_id: Annotated[int, typer.Argument()],
    output: Annotated[Path, typer.Option("--output")],
) -> None:
    runtime = _runtime(ctx)
    _, runs = _eval_repos(runtime)
    count = export_blind(run_id, output, runs_repo=runs)
    console.print(f"Exported {count} blind review item(s) to {output}")


@eval_app.command("import-scores")
@cli_errors
def eval_import_scores(
    ctx: typer.Context,
    run_id: Annotated[int, typer.Argument()],
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
) -> None:
    runtime = _runtime(ctx)
    _, runs = _eval_repos(runtime)
    count = import_scores(run_id, path, runs_repo=runs)
    console.print(f"Imported {count} score(s) for run {run_id}")


@app.command("gui")
@cli_errors
def gui_command(
    ctx: typer.Context,
    host: Annotated[
        str | None,
        typer.Option("--host", help="Loopback bind address (default 127.0.0.1)."),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option("--port", min=1, max=65535, help="Bind port (default from config.gui.port)."),
    ] = None,
) -> None:
    """Launch the thin web GUI (ADR-036..040). Loopback only; no auth."""
    runtime = _runtime(ctx)
    selected_host = host or runtime.config.gui.host
    selected_port = port or runtime.config.gui.port
    # Defensive double-check; run_server also refuses non-loopback hosts.
    if selected_host not in {"127.0.0.1", "localhost", "::1"}:
        raise ConfigError(f"refusing non-loopback host '{selected_host}' (ADR-036: loopback only)")
    console.print(
        f"Starting paper-rag GUI on http://{selected_host}:{selected_port} "
        "(loopback only, single-user, no auth). Ctrl-C to stop."
    )
    from paper_rag.gui import run_server

    # ADR-040: the client factory is built here (cli.py is exempt from the provider-ban
    # invariant) and injected into run_server so gui/ never imports build_provider_clients.
    def client_factory(config: AppConfig) -> dict[str, LLMProvider]:
        return runtime.provider_clients(config)

    run_server(
        runtime.config,
        project_dir=runtime.config_path.parent,
        client_factory=client_factory,
        env=runtime.env,
        host=selected_host,
        port=selected_port,
    )


if __name__ == "__main__":
    app()
