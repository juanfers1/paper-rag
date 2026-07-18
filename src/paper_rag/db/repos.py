"""Thin repositories over the spec §5.1 tables. Narrow methods, no ORM (ADR-003)."""

import json
import sqlite3
import uuid


def _uuid() -> str:
    return uuid.uuid4().hex


class CollectionsRepo:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def get_by_name(self, name: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM collections WHERE name=? ORDER BY created_at LIMIT 1",
            (name,),
        ).fetchone()


class SourceDocumentsRepo:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def upsert(
        self,
        *,
        collection_id: str,
        external_id: str,
        title: str,
        content_hash: str,
        source_type: str = "pdf",
        metadata: dict | None = None,
    ) -> str:
        """Idempotent by (collection_id, external_id). Returns the row id."""
        existing = self._conn.execute(
            "SELECT id FROM source_documents WHERE collection_id=? AND external_id=?",
            (collection_id, external_id),
        ).fetchone()
        meta = json.dumps(metadata or {}, sort_keys=True)
        with self._conn:
            if existing:
                self._conn.execute(
                    "UPDATE source_documents SET title=?, content_hash=?, metadata_json=?, "
                    "updated_at=datetime('now') WHERE id=?",
                    (title, content_hash, meta, existing["id"]),
                )
                return str(existing["id"])
            doc_id = _uuid()
            self._conn.execute(
                "INSERT INTO source_documents (id, collection_id, external_id, title, "
                "source_type, content_hash, metadata_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (doc_id, collection_id, external_id, title, source_type, content_hash, meta),
            )
            return doc_id

    def get_by_external_id(self, external_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM source_documents WHERE external_id=?", (external_id,)
        ).fetchone()

    def list_all(self) -> list[sqlite3.Row]:
        return list(
            self._conn.execute("SELECT * FROM source_documents ORDER BY created_at, external_id")
        )

    def known_external_ids(self) -> set[str]:
        return {
            str(row["external_id"])
            for row in self._conn.execute("SELECT external_id FROM source_documents")
        }


class JobsRepo:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def get_or_create(
        self,
        *,
        project_id: str,
        task_name: str,
        idempotency_key: str,
        requested_model_id: str | None,
        prompt_version: str,
        config_hash: str,
        input_content_hash: str,
        metadata: dict | None = None,
    ) -> tuple[str, bool]:
        """Returns (job_id, created). UNIQUE(task_name, idempotency_key) makes re-runs
        reuse the existing job row (resume semantics, spec §6)."""
        row = self._conn.execute(
            "SELECT id FROM jobs WHERE task_name=? AND idempotency_key=?",
            (task_name, idempotency_key),
        ).fetchone()
        if row:
            return str(row["id"]), False
        job_id = _uuid()
        with self._conn:
            self._conn.execute(
                "INSERT INTO jobs (id, project_id, task_name, idempotency_key, "
                "requested_model_id, prompt_version, config_hash, input_content_hash, "
                "metadata_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    project_id,
                    task_name,
                    idempotency_key,
                    requested_model_id,
                    prompt_version,
                    config_hash,
                    input_content_hash,
                    json.dumps(metadata or {}, sort_keys=True),
                ),
            )
        return job_id, True

    def finish(
        self,
        job_id: str,
        *,
        status: str,
        effective_model_id: str | None = None,
        fallback_used: bool = False,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE jobs SET status=?, effective_model_id=?, fallback_used=?, "
                "finished_at=datetime('now'), error_code=?, error_message=? WHERE id=?",
                (
                    status,
                    effective_model_id,
                    int(fallback_used),
                    error_code,
                    error_message,
                    job_id,
                ),
            )

    def get(self, job_id: str) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()


class ProviderCallsRepo:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def insert(
        self,
        *,
        job_id: str,
        provider_name: str,
        protocol: str,
        requested_model_id: str,
        effective_model_id: str | None,
        status: str,
        input_tokens: int | None,
        output_tokens: int | None,
        estimated_cost_usd: float | None,
        pricing_snapshot: dict | None,
        latency_ms: int,
        fallback_used: bool,
        provider_request_id: str | None = None,
        error_type: str | None = None,
        error_message: str | None = None,
        request_metadata: dict | None = None,
        response_metadata: dict | None = None,
    ) -> int:
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO provider_calls (job_id, provider_name, protocol, "
                "requested_model_id, effective_model_id, provider_request_id, status, "
                "input_tokens, output_tokens, estimated_cost_usd, pricing_snapshot_json, "
                "latency_ms, fallback_used, error_type, error_message, "
                "request_metadata_json, response_metadata_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    provider_name,
                    protocol,
                    requested_model_id,
                    effective_model_id,
                    provider_request_id,
                    status,
                    input_tokens,
                    output_tokens,
                    estimated_cost_usd,
                    json.dumps(pricing_snapshot, sort_keys=True) if pricing_snapshot else None,
                    latency_ms,
                    int(fallback_used),
                    error_type,
                    error_message,
                    json.dumps(request_metadata or {}, sort_keys=True),
                    json.dumps(response_metadata or {}, sort_keys=True),
                ),
            )
        return int(cur.lastrowid)

    def get(self, call_id: int) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM provider_calls WHERE id=?", (call_id,)).fetchone()

    def list_for_job(self, job_id: str) -> list[sqlite3.Row]:
        return list(
            self._conn.execute("SELECT * FROM provider_calls WHERE job_id=? ORDER BY id", (job_id,))
        )


class EvaluationExamplesRepo:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def upsert_idempotent(
        self,
        *,
        example_id: str,
        dataset_name: str,
        dataset_version: str,
        split: str,
        example_type: str,
        payload_json: str,
        content_hash: str,
    ) -> str:
        """Returns 'inserted', 'unchanged', or 'conflict' (same id, different content).
        Import is idempotent (spec §13.6): re-importing identical data is a no-op."""
        row = self._conn.execute(
            "SELECT content_hash FROM evaluation_examples "
            "WHERE dataset_name=? AND dataset_version=? AND id=?",
            (dataset_name, dataset_version, example_id),
        ).fetchone()
        if row:
            return "unchanged" if row["content_hash"] == content_hash else "conflict"
        with self._conn:
            self._conn.execute(
                "INSERT INTO evaluation_examples (id, dataset_name, dataset_version, split, "
                "example_type, payload_json, content_hash) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    example_id,
                    dataset_name,
                    dataset_version,
                    split,
                    example_type,
                    payload_json,
                    content_hash,
                ),
            )
        return "inserted"

    def list_dataset(self, dataset_name: str, dataset_version: str) -> list[sqlite3.Row]:
        return list(
            self._conn.execute(
                "SELECT * FROM evaluation_examples WHERE dataset_name=? AND dataset_version=? "
                "ORDER BY id",
                (dataset_name, dataset_version),
            )
        )

    def get(
        self,
        dataset_name: str,
        dataset_version: str,
        example_id: str,
    ) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM evaluation_examples WHERE dataset_name=? AND dataset_version=? AND id=?",
            (dataset_name, dataset_version, example_id),
        ).fetchone()


class EvaluationRunsRepo:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def create(
        self,
        *,
        dataset_name: str,
        dataset_version: str,
        task_name: str,
        config_hash: str,
        prompt_version: str,
        requested_models: list[str],
        fallback_disabled: bool = True,
        notes: str | None = None,
        split: str = "dev",
        git_commit: str = "unknown",
    ) -> int:
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO evaluation_runs (dataset_name, dataset_version, task_name, "
                "config_hash, prompt_version, requested_models_json, fallback_disabled, notes, "
                "split, git_commit) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    dataset_name,
                    dataset_version,
                    task_name,
                    config_hash,
                    prompt_version,
                    json.dumps(requested_models),
                    int(fallback_disabled),
                    notes,
                    split,
                    git_commit,
                ),
            )
        return int(cur.lastrowid)

    def find_resumable(
        self,
        dataset_name: str,
        dataset_version: str,
        task_name: str,
        config_hash: str,
        prompt_version: str,
        split: str | None = None,
    ) -> sqlite3.Row | None:
        sql = (
            "SELECT * FROM evaluation_runs WHERE dataset_name=? AND dataset_version=? "
            "AND task_name=? AND config_hash=? AND prompt_version=? AND status='running'"
        )
        params: list[object] = [
            dataset_name,
            dataset_version,
            task_name,
            config_hash,
            prompt_version,
        ]
        if split is not None:
            sql += " AND split=?"
            params.append(split)
        sql += " ORDER BY id DESC LIMIT 1"
        return self._conn.execute(sql, params).fetchone()

    def finish(
        self,
        run_id: int,
        *,
        status: str,
        summary_metrics_json: str | None,
        effective_models: list[str] | None = None,
        input_hashes: list[str] | None = None,
        retrieval_context_ids: list[str] | None = None,
        usage: dict | None = None,
        estimated_cost_usd: float | None = None,
        latency_ms: int | None = None,
    ) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE evaluation_runs SET status=?, summary_metrics_json=?, "
                "effective_models_json=?, input_hashes_json=?, "
                "retrieval_context_ids_json=?, usage_json=?, estimated_cost_usd=?, "
                "latency_ms=?, finished_at=datetime('now') WHERE id=?",
                (
                    status,
                    summary_metrics_json,
                    json.dumps(effective_models or []),
                    json.dumps(input_hashes or []),
                    json.dumps(retrieval_context_ids or []),
                    json.dumps(usage or {}, sort_keys=True),
                    estimated_cost_usd,
                    latency_ms,
                    run_id,
                ),
            )

    def set_notes(self, run_id: int, notes: str) -> None:
        with self._conn:
            self._conn.execute("UPDATE evaluation_runs SET notes=? WHERE id=?", (notes, run_id))

    def get(self, run_id: int) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM evaluation_runs WHERE id=?", (run_id,)).fetchone()

    def add_result(
        self,
        *,
        run_id: int,
        example_id: str,
        rank: int | None,
        candidate_id: str | None,
        candidate_source_id: str | None,
        score: float | None,
        signal: str,
        metadata: dict | None = None,
    ) -> int:
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO retrieval_results (evaluation_run_id, evaluation_example_id, "
                "rank, candidate_id, candidate_source_id, score, signal, metadata_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    example_id,
                    rank,
                    candidate_id,
                    candidate_source_id,
                    score,
                    signal,
                    json.dumps(metadata or {}, sort_keys=True),
                ),
            )
        return int(cur.lastrowid)

    def results(self, run_id: int) -> list[sqlite3.Row]:
        return list(
            self._conn.execute(
                "SELECT * FROM retrieval_results WHERE evaluation_run_id=? "
                "ORDER BY evaluation_example_id, rank",
                (run_id,),
            )
        )

    def example_ids_with_results(self, run_id: int) -> set[str]:
        return {
            row["evaluation_example_id"]
            for row in self._conn.execute(
                "SELECT DISTINCT evaluation_example_id FROM retrieval_results "
                "WHERE evaluation_run_id=?",
                (run_id,),
            )
        }

    def update_result_metadata(self, result_id: int, metadata: dict) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE retrieval_results SET metadata_json=? WHERE id=?",
                (json.dumps(metadata, sort_keys=True), result_id),
            )

    def get_result(self, result_id: int) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM retrieval_results WHERE id=?",
            (result_id,),
        ).fetchone()


# Compatibility names frozen by plan §4.2. They remain thin repositories over the
# physical table names mandated by spec §5.1.
PapersRepo = SourceDocumentsRepo
GenerationRecordsRepo = ProviderCallsRepo
RetrievalRunsRepo = EvaluationRunsRepo
EvalDatasetsRepo = EvaluationExamplesRepo
EvalRunsRepo = EvaluationRunsRepo
