"""Typer CLI. This is the only layer that renders user-facing output."""

from __future__ import annotations

import functools
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from rich.console import Console
from rich.table import Table

from paper_rag.config import AppConfig, load_env, missing_provider_secrets
from paper_rag.core import (
    AskDeps,
    SentenceTransformerEmbedder,
    VectorStore,
    ask,
    chunk_paper,
    ingest_pdf,
)
from paper_rag.db import (
    CollectionsRepo,
    Database,
    EvaluationExamplesRepo,
    EvaluationRunsRepo,
    JobsRepo,
    ProviderCallsRepo,
    SourceDocumentsRepo,
    ensure_bootstrap,
)
from paper_rag.errors import ConfigError, EvalError, PaperRagError
from paper_rag.eval import (
    export_blind,
    import_dataset,
    import_scores,
    render_report,
    run_model_output,
    run_retrieval_baseline,
)
from paper_rag.policy import PolicyEngine
from paper_rag.providers import ProviderRegistry, build_provider_clients

app = typer.Typer(no_args_is_help=True, help="Local, traceable RAG over research papers.")
db_app = typer.Typer(no_args_is_help=True, help="SQLite schema and bootstrap commands.")
config_app = typer.Typer(no_args_is_help=True, help="Configuration validation.")
providers_app = typer.Typer(no_args_is_help=True, help="Provider configuration validation.")
eval_app = typer.Typer(no_args_is_help=True, help="Golden-set evaluation harness.")
app.add_typer(db_app, name="db")
app.add_typer(config_app, name="config")
app.add_typer(providers_app, name="providers")
app.add_typer(eval_app, name="eval")

console = Console()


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
    _config: AppConfig | None = field(default=None, init=False)
    _env: dict[str, str] | None = field(default=None, init=False)
    _database: Database | None = field(default=None, init=False)
    _applied_migrations: list[str] = field(default_factory=list, init=False)
    _ids: dict[str, str] | None = field(default=None, init=False)
    _store: VectorStore | None = field(default=None, init=False)

    @property
    def config(self) -> AppConfig:
        if self._config is None:
            self._config = AppConfig.load(self.config_path, self.env)
        return self._config

    @property
    def env(self) -> dict[str, str]:
        if self._env is None:
            self._env = load_env(self.config_path.parent / ".env")
        return self._env

    def path(self, configured: Path) -> Path:
        return configured if configured.is_absolute() else self.config_path.parent / configured

    @property
    def database(self) -> Database:
        if self._database is None:
            self._database = Database(self.path(self.config.paths.db))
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
    def store(self) -> VectorStore:
        if self._store is None:
            self._store = VectorStore(
                self.path(self.config.paths.chroma),
                _make_embedder(self.config.retrieval.embedder),
            )
        return self._store

    def registry(self, prompt_version: str = "v1") -> ProviderRegistry:
        clients = build_provider_clients(self.config, self.env)
        connection = self.database.connect()
        return ProviderRegistry(
            self.config,
            JobsRepo(connection),
            ProviderCallsRepo(connection),
            clients,
            project_id=self.ids["project_id"],
            prompt_version=prompt_version,
            secret_values=[
                self.env.get(self.config.api_key_env_for(name), "")
                for name in self.config.providers
            ],
        )


def _make_embedder(model_name: str):  # type: ignore[no-untyped-def]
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
    ctx.obj = Runtime(config_path.expanduser().resolve())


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
    root = directory or runtime.path(runtime.config.paths.raw_pdfs)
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


@app.command("ask")
@cli_errors
def ask_command(
    ctx: typer.Context,
    question: Annotated[str, typer.Argument()],
    collection: Annotated[str | None, typer.Option("--collection")] = None,
    top_k: Annotated[int | None, typer.Option("--top-k", min=1)] = None,
    prompt_version: Annotated[str, typer.Option("--prompt-version")] = "ask-v1",
) -> None:
    runtime = _runtime(ctx)
    result = ask(
        question,
        deps=AskDeps(
            store=runtime.store,
            engine=PolicyEngine(runtime.config),
            providers=runtime.registry(prompt_version=prompt_version),
            top_k=top_k or runtime.config.retrieval.top_k,
            collection=collection,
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
    console.print(
        f"\nrecord_id={result.record_id} requested={result.requested_model_id} "
        f"effective={result.effective_model_id}"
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
) -> None:
    runtime = _runtime(ctx)
    examples, runs = _eval_repos(runtime)
    if task == "retrieval-baseline":
        run_id = run_retrieval_baseline(
            dataset_id,
            store=runtime.store,
            examples_repo=examples,
            runs_repo=runs,
            config=runtime.config,
            split=split,
            repo_root=runtime.config_path.parent,
        )
    elif task == "model-output":
        if models_config is None:
            raise EvalError("--models-config is required for task model-output")
        model_ids, collection = _models_routing(models_config)
        run_id = run_model_output(
            dataset_id,
            model_ids=model_ids,
            examples_repo=examples,
            runs_repo=runs,
            config=runtime.config,
            engine=PolicyEngine(runtime.config),
            providers=runtime.registry(prompt_version="hint-v0"),
            store=runtime.store,
            split=split,
            collection=collection,
            repo_root=runtime.config_path.parent,
        )
    else:
        raise EvalError("--task must be retrieval-baseline or model-output")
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
        output.write_text(report, encoding="utf-8")
        console.print(f"Wrote report: {output}")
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


if __name__ == "__main__":
    app()
