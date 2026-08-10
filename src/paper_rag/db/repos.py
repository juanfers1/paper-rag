"""Thin repositories over the spec §5.1 tables. Narrow methods, no ORM (ADR-003)."""

import json
import sqlite3
import uuid
from typing import TypedDict

from paper_rag.domain.proof_audit import ProofAuditEnvelope, ProofAuditResult


def _uuid() -> str:
    return uuid.uuid4().hex


class CorrectionFields(TypedDict):
    """Corrected ProofUnit boundaries from a ``fix`` review verdict."""

    new_unit_id: str
    statement_text: str
    proof_text: str
    char_start: int
    char_end: int
    statement_char_start: int
    statement_char_end: int
    proof_char_start: int
    proof_char_end: int


class ReviewVerdict(TypedDict):
    """One blind-review decision to apply; ``correction`` is set only for ``fix``."""

    unit_id: str
    status: str
    review_metadata: dict[str, object]
    correction: CorrectionFields | None


class RetrievalResultInput(TypedDict):
    """One retrieval row for atomic per-example evaluation persistence."""

    example_id: str
    rank: int | None
    candidate_id: str | None
    candidate_source_id: str | None
    score: float | None
    signal: str
    metadata: dict[str, object]


class CollectionsRepo:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def get_by_name(self, name: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM collections WHERE name=? ORDER BY created_at LIMIT 1",
            (name,),
        ).fetchone()

    def get_by_id(self, collection_id: str) -> sqlite3.Row | None:
        """Narrow lookup by primary key (ADR-042). Callers still verify ``project_id``
        themselves: a row existing under a different project is not this caller's collection."""
        return self._conn.execute(
            "SELECT * FROM collections WHERE id=?",
            (collection_id,),
        ).fetchone()

    def get_by_project_and_name(self, project_id: str, name: str) -> sqlite3.Row | None:
        """Narrow, project-scoped lookup (ADR-042).

        Unlike ``get_by_name``, this can never return a same-named collection that belongs to a
        different project: ``UNIQUE(project_id, name)`` (migrations/0001_init.sql) guarantees at
        most one row matches. Data-plane scope resolution must use this method, never
        ``get_by_name``, which has no project filter and would silently pick an arbitrary
        same-named collection across projects.
        """
        return self._conn.execute(
            "SELECT * FROM collections WHERE project_id=? AND name=?",
            (project_id, name),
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

    def get_by_id(self, source_document_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM source_documents WHERE id=?", (source_document_id,)
        ).fetchone()

    def get_by_collection_and_external_id(
        self,
        collection_id: str,
        external_id: str,
    ) -> sqlite3.Row | None:
        """Narrow, collection-scoped lookup (ADR-042).

        ``external_id`` (``paper_id``) is only unique *within* a collection
        (``UNIQUE(collection_id, external_id)``, migrations/0001_init.sql): the same paper hash
        can legitimately exist in two different collections with different title/metadata.
        Citation hydration must use this method, never ``get_by_external_id``, which has no
        collection filter and can attribute one collection's metadata to another's citation.
        """
        return self._conn.execute(
            "SELECT * FROM source_documents WHERE collection_id=? AND external_id=?",
            (collection_id, external_id),
        ).fetchone()

    def list_external_ids_for_collection(self, collection_id: str) -> frozenset[str]:
        """Exact ``allowed_paper_ids`` for one collection (ADR-042): the canonical membership
        set a ``CollectionScope`` is built from."""
        return frozenset(
            str(row["external_id"])
            for row in self._conn.execute(
                "SELECT external_id FROM source_documents WHERE collection_id=?",
                (collection_id,),
            )
        )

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

    def find(self, task_name: str, idempotency_key: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM jobs WHERE task_name=? AND idempotency_key=?",
            (task_name, idempotency_key),
        ).fetchone()

    def restart(self, job_id: str) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE jobs SET status='running', effective_model_id=NULL, "
                "finished_at=NULL, error_code=NULL, error_message=NULL WHERE id=?",
                (job_id,),
            )

    def merge_metadata(self, job_id: str, values: dict[str, object]) -> None:
        row = self.get(job_id)
        if row is None:
            raise KeyError(f"job not found: {job_id}")
        metadata = json.loads(row["metadata_json"] or "{}")
        metadata.update(values)
        with self._conn:
            self._conn.execute(
                "UPDATE jobs SET metadata_json=? WHERE id=?",
                (json.dumps(metadata, sort_keys=True), job_id),
            )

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

    def list_for_task(
        self,
        task_name: str,
        *,
        project_id: str | None = None,
    ) -> list[sqlite3.Row]:
        if project_id is not None:
            return list(
                self._conn.execute(
                    "SELECT * FROM jobs WHERE task_name=? AND project_id=? ORDER BY started_at, id",
                    (task_name, project_id),
                )
            )
        return list(
            self._conn.execute(
                "SELECT * FROM jobs WHERE task_name=? ORDER BY started_at, id",
                (task_name,),
            )
        )

    def provider_cost_for_jobs(self, job_ids: list[str]) -> tuple[float, bool]:
        """Return known successful-call cost and whether any successful cost is unknown."""

        if not job_ids:
            return 0.0, False
        placeholders = ", ".join("?" for _ in job_ids)
        row = self._conn.execute(
            f"SELECT COALESCE(SUM(estimated_cost_usd), 0.0) AS total, "
            f"SUM(CASE WHEN estimated_cost_usd IS NULL THEN 1 ELSE 0 END) AS unknown "
            f"FROM provider_calls WHERE status='ok' AND job_id IN ({placeholders})",
            job_ids,
        ).fetchone()
        return float(row["total"]), bool(row["unknown"])


class ProofUnitsRepo:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def add_proposed(
        self,
        *,
        unit_id: str,
        source_document_id: str,
        paper_id: str,
        statement_text: str,
        proof_text: str,
        char_start: int,
        char_end: int,
        statement_char_start: int,
        statement_char_end: int,
        proof_char_start: int,
        proof_char_end: int,
        statement_kind: str,
        parser_version: str,
        job_id: str,
        metadata: dict[str, object] | None = None,
    ) -> bool:
        if self.get(unit_id) is not None:
            return False
        with self._conn:
            self._conn.execute(
                "INSERT INTO proof_units (id, source_document_id, paper_id, statement_text, "
                "proof_text, char_start, char_end, statement_char_start, statement_char_end, "
                "proof_char_start, proof_char_end, statement_kind, parser_version, status, "
                "job_id, metadata_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                "'proposed', ?, ?)",
                (
                    unit_id,
                    source_document_id,
                    paper_id,
                    statement_text,
                    proof_text,
                    char_start,
                    char_end,
                    statement_char_start,
                    statement_char_end,
                    proof_char_start,
                    proof_char_end,
                    statement_kind,
                    parser_version,
                    job_id,
                    json.dumps(metadata or {}, sort_keys=True),
                ),
            )
        return True

    def get(self, unit_id: str) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM proof_units WHERE id=?", (unit_id,)).fetchone()

    def get_with_source(self, unit_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT proof_units.*, source_documents.title AS source_title "
            "FROM proof_units JOIN source_documents "
            "ON source_documents.id=proof_units.source_document_id WHERE proof_units.id=?",
            (unit_id,),
        ).fetchone()

    def list_for_job(self, job_id: str) -> list[sqlite3.Row]:
        return list(
            self._conn.execute(
                "SELECT * FROM proof_units WHERE job_id=? ORDER BY char_start, id",
                (job_id,),
            )
        )

    def list_for_paper(
        self,
        paper_id: str,
        *,
        status: str | None = None,
    ) -> list[sqlite3.Row]:
        if status is None:
            return list(
                self._conn.execute(
                    "SELECT * FROM proof_units WHERE paper_id=? ORDER BY char_start, id",
                    (paper_id,),
                )
            )
        return list(
            self._conn.execute(
                "SELECT * FROM proof_units WHERE paper_id=? AND status=? ORDER BY char_start, id",
                (paper_id, status),
            )
        )

    def list_by_status(self, status: str) -> list[sqlite3.Row]:
        return list(
            self._conn.execute(
                "SELECT * FROM proof_units WHERE status=? ORDER BY paper_id, char_start, id",
                (status,),
            )
        )

    def _set_review_row(
        self,
        unit_id: str,
        *,
        status: str,
        review_metadata: dict[str, object],
    ) -> None:
        """UPDATE without committing; the caller owns the transaction."""
        row = self.get(unit_id)
        if row is None:
            raise KeyError(f"proof unit not found: {unit_id}")
        metadata = json.loads(row["metadata_json"] or "{}")
        metadata.update(review_metadata)
        self._conn.execute(
            "UPDATE proof_units SET status=?, metadata_json=?, "
            "updated_at=datetime('now') WHERE id=?",
            (status, json.dumps(metadata, sort_keys=True), unit_id),
        )

    def set_review(
        self,
        unit_id: str,
        *,
        status: str,
        review_metadata: dict[str, object],
    ) -> None:
        with self._conn:
            self._set_review_row(unit_id, status=status, review_metadata=review_metadata)

    def _correct_and_validate_row(
        self,
        unit_id: str,
        *,
        correction: CorrectionFields,
        review_metadata: dict[str, object],
    ) -> str:
        """UPDATE without committing; the caller owns the transaction."""
        row = self.get(unit_id)
        if row is None:
            raise KeyError(f"proof unit not found: {unit_id}")
        metadata = json.loads(row["metadata_json"] or "{}")
        metadata.update(review_metadata)
        metadata["corrected_from"] = unit_id
        self._conn.execute(
            "UPDATE proof_units SET id=?, statement_text=?, proof_text=?, char_start=?, "
            "char_end=?, statement_char_start=?, statement_char_end=?, proof_char_start=?, "
            "proof_char_end=?, status='validated', metadata_json=?, "
            "updated_at=datetime('now') WHERE id=?",
            (
                correction["new_unit_id"],
                correction["statement_text"],
                correction["proof_text"],
                correction["char_start"],
                correction["char_end"],
                correction["statement_char_start"],
                correction["statement_char_end"],
                correction["proof_char_start"],
                correction["proof_char_end"],
                json.dumps(metadata, sort_keys=True),
                unit_id,
            ),
        )
        return correction["new_unit_id"]

    def correct_and_validate(
        self,
        unit_id: str,
        *,
        new_unit_id: str,
        statement_text: str,
        proof_text: str,
        char_start: int,
        char_end: int,
        statement_char_start: int,
        statement_char_end: int,
        proof_char_start: int,
        proof_char_end: int,
        review_metadata: dict[str, object],
    ) -> str:
        correction: CorrectionFields = {
            "new_unit_id": new_unit_id,
            "statement_text": statement_text,
            "proof_text": proof_text,
            "char_start": char_start,
            "char_end": char_end,
            "statement_char_start": statement_char_start,
            "statement_char_end": statement_char_end,
            "proof_char_start": proof_char_start,
            "proof_char_end": proof_char_end,
        }
        with self._conn:
            return self._correct_and_validate_row(
                unit_id,
                correction=correction,
                review_metadata=review_metadata,
            )

    def apply_review_verdicts(self, verdicts: list[ReviewVerdict]) -> None:
        """Apply every blind-review verdict in ONE transaction.

        Callers must validate all corrections (including boundary collisions)
        before invoking this, so a bad verdict can never leave earlier
        decisions partially applied (PR-2 review finding G.2b).
        """
        with self._conn:
            for verdict in verdicts:
                correction = verdict["correction"]
                if correction is None:
                    self._set_review_row(
                        verdict["unit_id"],
                        status=verdict["status"],
                        review_metadata=verdict["review_metadata"],
                    )
                else:
                    self._correct_and_validate_row(
                        verdict["unit_id"],
                        correction=correction,
                        review_metadata=verdict["review_metadata"],
                    )

    def count_by_status(self, status: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM proof_units WHERE status=?",
            (status,),
        ).fetchone()
        return int(row["n"])


class TechniqueCardsRepo:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def add(
        self,
        *,
        card_id: str,
        proof_unit_id: str,
        job_id: str,
        techniques: list[str],
        summary: str,
        evidence_quotes: list[str],
        taxonomy_version: str,
        metadata: dict[str, object] | None = None,
    ) -> bool:
        existing = self.get_for_unit(proof_unit_id, taxonomy_version)
        if existing is not None:
            return False
        with self._conn:
            self._conn.execute(
                "INSERT INTO technique_cards (id, proof_unit_id, job_id, techniques_json, "
                "summary, evidence_quotes_json, taxonomy_version, metadata_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    card_id,
                    proof_unit_id,
                    job_id,
                    json.dumps(techniques, sort_keys=True),
                    summary,
                    json.dumps(evidence_quotes, sort_keys=True),
                    taxonomy_version,
                    json.dumps(metadata or {}, sort_keys=True),
                ),
            )
        return True

    def get(self, card_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM technique_cards WHERE id=?",
            (card_id,),
        ).fetchone()

    def get_for_unit(self, proof_unit_id: str, taxonomy_version: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM technique_cards WHERE proof_unit_id=? AND taxonomy_version=?",
            (proof_unit_id, taxonomy_version),
        ).fetchone()

    def list_all(self) -> list[sqlite3.Row]:
        return list(self._conn.execute("SELECT * FROM technique_cards ORDER BY created_at, id"))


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
        if cur.lastrowid is None:
            raise RuntimeError("SQLite did not return a provider call id")
        return cur.lastrowid

    def get(self, call_id: int) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM provider_calls WHERE id=?", (call_id,)).fetchone()

    def list_for_job(self, job_id: str) -> list[sqlite3.Row]:
        return list(
            self._conn.execute("SELECT * FROM provider_calls WHERE job_id=? ORDER BY id", (job_id,))
        )

    def list_for_jobs(self, job_ids: list[str]) -> list[sqlite3.Row]:
        if not job_ids:
            return []
        placeholders = ", ".join("?" for _ in job_ids)
        return list(
            self._conn.execute(
                f"SELECT * FROM provider_calls WHERE job_id IN ({placeholders}) ORDER BY id",
                job_ids,
            )
        )


class SocraticSessionsRepo:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def create(
        self,
        *,
        project_id: str,
        statement: str,
        user_progress: str,
        collection: str | None = None,
        session_id: str | None = None,
    ) -> str:
        new_id = session_id or _uuid()
        with self._conn:
            self._conn.execute(
                "INSERT INTO socratic_sessions "
                "(id, project_id, statement, user_progress, collection) "
                "VALUES (?, ?, ?, ?, ?)",
                (new_id, project_id, statement, user_progress, collection),
            )
        return new_id

    def get(self, session_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM socratic_sessions WHERE id=?",
            (session_id,),
        ).fetchone()

    def get_for_project(self, session_id: str, project_id: str) -> sqlite3.Row | None:
        """Narrow, project-scoped lookup (S07/ADR-043, same pattern as S03/ADR-042's
        ``CollectionsRepo.get_by_project_and_name``). Unlike ``get``, this can never
        return a session belonging to a *different* project: a guessed/forged foreign
        session id must fail closed as "not found," not silently resolve. GUI detail
        and mutation routes must use this, never the unscoped ``get``."""
        return self._conn.execute(
            "SELECT * FROM socratic_sessions WHERE id=? AND project_id=?",
            (session_id, project_id),
        ).fetchone()

    def list_all(self, *, project_id: str | None = None) -> list[sqlite3.Row]:
        if project_id is None:
            return list(
                self._conn.execute("SELECT * FROM socratic_sessions ORDER BY created_at, id")
            )
        return list(
            self._conn.execute(
                "SELECT * FROM socratic_sessions WHERE project_id=? ORDER BY created_at, id",
                (project_id,),
            )
        )

    def set_status(self, session_id: str, status: str) -> None:
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE socratic_sessions SET status=?, updated_at=datetime('now') WHERE id=?",
                (status, session_id),
            )
        if cursor.rowcount == 0:
            raise KeyError(f"socratic session not found: {session_id}")

    def mark_unblocked(self, session_id: str, level: int, note: str | None = None) -> None:
        if not 1 <= level <= 4:
            raise ValueError("unlock level must be between 1 and 4")
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE socratic_sessions SET status='unblocked', unlock_level=?, "
                "unlock_note=?, updated_at=datetime('now') WHERE id=?",
                (level, note, session_id),
            )
        if cursor.rowcount == 0:
            raise KeyError(f"socratic session not found: {session_id}")


class SocraticTurnsRepo:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def add(
        self,
        *,
        session_id: str,
        level: int,
        hint_text: str,
        job_id: str,
        guard_passed: bool,
        guard_violations: list[dict[str, object]],
        retrieval_context_ids: list[str],
        turn_id: str | None = None,
    ) -> tuple[str, bool]:
        existing = self.get_for_level(session_id, level)
        if existing is not None:
            return str(existing["id"]), False
        new_id = turn_id or _uuid()
        with self._conn:
            self._conn.execute(
                "INSERT INTO socratic_turns "
                "(id, session_id, level, hint_text, job_id, guard_passed, "
                "guard_violations_json, retrieval_context_ids_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    new_id,
                    session_id,
                    level,
                    hint_text,
                    job_id,
                    int(guard_passed),
                    json.dumps(guard_violations, sort_keys=True),
                    json.dumps(retrieval_context_ids),
                ),
            )
        return new_id, True

    def get(self, turn_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM socratic_turns WHERE id=?",
            (turn_id,),
        ).fetchone()

    def replace(
        self,
        turn_id: str,
        *,
        hint_text: str,
        job_id: str,
        guard_passed: bool,
        guard_violations: list[dict[str, object]],
        retrieval_context_ids: list[str],
    ) -> None:
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE socratic_turns SET hint_text=?, job_id=?, guard_passed=?, "
                "guard_violations_json=?, retrieval_context_ids_json=? WHERE id=?",
                (
                    hint_text,
                    job_id,
                    int(guard_passed),
                    json.dumps(guard_violations, sort_keys=True),
                    json.dumps(retrieval_context_ids),
                    turn_id,
                ),
            )
        if cursor.rowcount == 0:
            raise KeyError(f"socratic turn not found: {turn_id}")

    def get_for_level(self, session_id: str, level: int) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM socratic_turns WHERE session_id=? AND level=?",
            (session_id, level),
        ).fetchone()

    def list_for_session(self, session_id: str) -> list[sqlite3.Row]:
        return list(
            self._conn.execute(
                "SELECT * FROM socratic_turns WHERE session_id=? ORDER BY level, created_at, id",
                (session_id,),
            )
        )

    def list_all_with_jobs(
        self,
        *,
        project_id: str | None = None,
    ) -> list[sqlite3.Row]:
        if project_id is not None:
            return list(
                self._conn.execute(
                    "SELECT socratic_turns.*, jobs.metadata_json AS job_metadata_json "
                    "FROM socratic_turns "
                    "JOIN socratic_sessions ON socratic_sessions.id=socratic_turns.session_id "
                    "JOIN jobs ON jobs.id=socratic_turns.job_id "
                    "WHERE socratic_sessions.project_id=? AND jobs.project_id=? "
                    "ORDER BY socratic_turns.session_id, socratic_turns.level, "
                    "socratic_turns.created_at, socratic_turns.id",
                    (project_id, project_id),
                )
            )
        return list(
            self._conn.execute(
                "SELECT socratic_turns.*, jobs.metadata_json AS job_metadata_json "
                "FROM socratic_turns JOIN jobs ON jobs.id=socratic_turns.job_id "
                "ORDER BY socratic_turns.session_id, socratic_turns.level, "
                "socratic_turns.created_at, socratic_turns.id"
            )
        )


class FormalizationSessionsRepo:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def create(
        self,
        *,
        project_id: str,
        statement_text: str,
        collection: str | None = None,
        session_id: str | None = None,
    ) -> str:
        new_id = session_id or _uuid()
        with self._conn:
            self._conn.execute(
                "INSERT INTO formalization_sessions "
                "(id, project_id, statement_text, collection) VALUES (?, ?, ?, ?)",
                (new_id, project_id, statement_text, collection),
            )
        return new_id

    def get(self, session_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM formalization_sessions WHERE id=?",
            (session_id,),
        ).fetchone()

    def get_for_project(self, session_id: str, project_id: str) -> sqlite3.Row | None:
        """Narrow, project-scoped lookup (S07/ADR-043, same pattern as S03/ADR-042's
        ``CollectionsRepo.get_by_project_and_name``). Unlike ``get``, this can never
        return a session belonging to a *different* project: a guessed/forged foreign
        session id must fail closed as "not found," not silently resolve. GUI detail
        and mutation routes must use this, never the unscoped ``get``."""
        return self._conn.execute(
            "SELECT * FROM formalization_sessions WHERE id=? AND project_id=?",
            (session_id, project_id),
        ).fetchone()

    def list_all(self, *, project_id: str | None = None) -> list[sqlite3.Row]:
        if project_id is None:
            return list(
                self._conn.execute("SELECT * FROM formalization_sessions ORDER BY created_at, id")
            )
        return list(
            self._conn.execute(
                "SELECT * FROM formalization_sessions WHERE project_id=? ORDER BY created_at, id",
                (project_id,),
            )
        )

    def set_interpretation(
        self,
        session_id: str,
        *,
        status: str,
        interpretation_json: str,
    ) -> None:
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE formalization_sessions SET status=?, interpretation_json=?, "
                "updated_at=datetime('now') WHERE id=?",
                (status, interpretation_json, session_id),
            )
        if cursor.rowcount == 0:
            raise KeyError(f"formalization session not found: {session_id}")

    def set_generated_statement(
        self,
        session_id: str,
        *,
        status: str,
        generated_statement_json: str,
    ) -> None:
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE formalization_sessions SET status=?, generated_statement_json=?, "
                "updated_at=datetime('now') WHERE id=?",
                (status, generated_statement_json, session_id),
            )
        if cursor.rowcount == 0:
            raise KeyError(f"formalization session not found: {session_id}")

    def update_generated_statement_source(
        self,
        session_id: str,
        *,
        generated_statement_json: str,
    ) -> None:
        """Update lean source only; preserves current session status (PR-5 proof-search)."""
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE formalization_sessions SET generated_statement_json=?, "
                "updated_at=datetime('now') WHERE id=?",
                (generated_statement_json, session_id),
            )
        if cursor.rowcount == 0:
            raise KeyError(f"formalization session not found: {session_id}")

    def set_elaborated(self, session_id: str, *, toolchain_id: str) -> None:
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE formalization_sessions SET status='STATEMENT_ELABORATED', "
                "toolchain_id=?, updated_at=datetime('now') WHERE id=?",
                (toolchain_id, session_id),
            )
        if cursor.rowcount == 0:
            raise KeyError(f"formalization session not found: {session_id}")

    def set_failed(
        self,
        session_id: str,
        *,
        error_code: str,
        error_message: str,
        toolchain_id: str | None = None,
    ) -> None:
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE formalization_sessions SET status='FAILED', error_code=?, "
                "error_message=?, toolchain_id=COALESCE(?, toolchain_id), "
                "updated_at=datetime('now') WHERE id=?",
                (error_code, error_message, toolchain_id, session_id),
            )
        if cursor.rowcount == 0:
            raise KeyError(f"formalization session not found: {session_id}")


class CompilerRunsRepo:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def insert(
        self,
        *,
        session_id: str,
        job_id: str,
        toolchain_id: str,
        submitted_source_hash: str,
        compiled_source_hash: str | None,
        exit_code: int | None,
        timed_out: bool,
        target_declaration_exists: bool | None,
        unsolved_goals: int | None,
        transitive_axioms: list[str],
        stdout: str | None,
        stderr: str | None,
        duration_ms: int | None,
        compiler_attempt_id: str | None = None,
        audit_attempt_id: str | None = None,
        compiled_artifact_hash: str | None = None,
        proof_audit: ProofAuditResult | None = None,
    ) -> int:
        proof_audit = proof_audit or ProofAuditResult()
        envelope: ProofAuditEnvelope | None = None
        if len(proof_audit.envelopes) == 1:
            try:
                envelope = ProofAuditEnvelope.model_validate(proof_audit.envelopes[0])
            except ValueError:
                pass
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO compiler_runs (session_id, job_id, toolchain_id, "
                "submitted_source_hash, compiled_source_hash, exit_code, timed_out, "
                "target_declaration_exists, unsolved_goals, transitive_axioms_json, "
                "stdout, stderr, duration_ms, compiler_attempt_id, compiled_artifact_hash, "
                "audit_status, audit_format_version, audit_envelope_json, audit_attempt_id, "
                "audit_target_declaration, "
                "audit_submitted_source_hash, audit_compiled_source_hash, "
                "audit_compiled_artifact_hash, audit_toolchain_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    job_id,
                    toolchain_id,
                    submitted_source_hash,
                    compiled_source_hash,
                    exit_code,
                    int(timed_out),
                    None if target_declaration_exists is None else int(target_declaration_exists),
                    unsolved_goals,
                    json.dumps(transitive_axioms, sort_keys=True),
                    stdout,
                    stderr,
                    duration_ms,
                    compiler_attempt_id,
                    compiled_artifact_hash,
                    proof_audit.status.value,
                    envelope.schema_version if envelope else None,
                    json.dumps(proof_audit.model_dump(mode="json"), sort_keys=True),
                    audit_attempt_id,
                    envelope.target_declaration if envelope else None,
                    envelope.submitted_source_hash if envelope else None,
                    envelope.compiled_source_hash if envelope else None,
                    envelope.compiled_artifact_hash if envelope else None,
                    envelope.toolchain_id if envelope else None,
                ),
            )
        if cur.lastrowid is None:
            raise RuntimeError("SQLite did not return a compiler run id")
        return cur.lastrowid

    def get(self, run_id: int) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM compiler_runs WHERE id=?", (run_id,)).fetchone()

    def list_for_session(self, session_id: str) -> list[sqlite3.Row]:
        return list(
            self._conn.execute(
                "SELECT * FROM compiler_runs WHERE session_id=? ORDER BY created_at, id",
                (session_id,),
            )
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
        if cur.lastrowid is None:
            raise RuntimeError("SQLite did not return an evaluation run id")
        return cur.lastrowid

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
        return self.add_results(
            run_id=run_id,
            rows=[
                RetrievalResultInput(
                    example_id=example_id,
                    rank=rank,
                    candidate_id=candidate_id,
                    candidate_source_id=candidate_source_id,
                    score=score,
                    signal=signal,
                    metadata=metadata or {},
                )
            ],
        )[0]

    def add_results(
        self,
        *,
        run_id: int,
        rows: list[RetrievalResultInput],
    ) -> list[int]:
        """Insert one example's result rows in a single transaction."""

        result_ids: list[int] = []
        with self._conn:
            for row in rows:
                cur = self._conn.execute(
                    "INSERT INTO retrieval_results (evaluation_run_id, evaluation_example_id, "
                    "rank, candidate_id, candidate_source_id, score, signal, metadata_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        run_id,
                        row["example_id"],
                        row["rank"],
                        row["candidate_id"],
                        row["candidate_source_id"],
                        row["score"],
                        row["signal"],
                        json.dumps(row["metadata"], sort_keys=True),
                    ),
                )
                if cur.lastrowid is None:
                    raise RuntimeError("SQLite did not return an evaluation result id")
                result_ids.append(cur.lastrowid)
        return result_ids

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
