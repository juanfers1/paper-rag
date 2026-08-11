"""Thin repositories over the spec §5.1 tables. Narrow methods, no ORM (ADR-003)."""

import hashlib
import json
import math
import sqlite3
import uuid
from dataclasses import dataclass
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


@dataclass(frozen=True)
class LeaseClaim:
    """Outcome of one S09A atomic claim attempt."""

    job_id: str
    acquired: bool
    state: str
    attempt_number: int
    fencing_token: int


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
    MAX_LEASE_DURATION_S = 300.0

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def _has_execution_schema(self) -> bool:
        return any(
            str(row["name"]) == "execution_state"
            for row in self._conn.execute("PRAGMA table_info(jobs)")
        )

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
        """Return ``(job_id, created)`` for a legacy synchronous caller.

        S09A scopes the SQL identity by project and durable action. Existing callers have
        no durable action yet, so they intentionally share the empty ``legacy`` action;
        provider execution adopts :meth:`claim_generation` in S09B.
        """
        execution_schema = self._has_execution_schema()
        if execution_schema:
            row = self._conn.execute(
                "SELECT id FROM jobs WHERE project_id=? AND task_name=? "
                "AND action_scope='legacy' AND action_id='' AND idempotency_key=?",
                (project_id, task_name, idempotency_key),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT id FROM jobs WHERE task_name=? AND idempotency_key=?",
                (task_name, idempotency_key),
            ).fetchone()
        if row:
            return str(row["id"]), False
        job_id = _uuid()
        with self._conn:
            if not execution_schema:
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
            self._conn.execute(
                "INSERT INTO jobs (id, project_id, task_name, idempotency_key, "
                "requested_model_id, prompt_version, config_hash, input_content_hash, "
                "metadata_json, session_scope, session_id, action_scope, action_id, "
                "canonical_input_hash, retention_owner_kind, retention_owner_id, "
                "execution_state) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'legacy', ?, "
                "'legacy', '', ?, 'legacy-job', ?, 'indeterminate')",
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
                    project_id,
                    input_content_hash,
                    job_id,
                ),
            )
        return job_id, True

    def find(self, task_name: str, idempotency_key: str) -> sqlite3.Row | None:
        """Legacy unscoped lookup; new execution code must use ``find_scoped``."""
        return self._conn.execute(
            "SELECT * FROM jobs WHERE task_name=? AND idempotency_key=? ORDER BY started_at, id",
            (task_name, idempotency_key),
        ).fetchone()

    def find_scoped(
        self,
        *,
        project_id: str,
        task_name: str,
        action_scope: str,
        action_id: str,
        idempotency_key: str,
    ) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM jobs WHERE project_id=? AND task_name=? AND action_scope=? "
            "AND action_id=? AND idempotency_key=?",
            (project_id, task_name, action_scope, action_id, idempotency_key),
        ).fetchone()

    def list_for_session(
        self, *, project_id: str, session_scope: str, session_id: str
    ) -> list[sqlite3.Row]:
        """Indexed typed-session query; metadata JSON is never scanned."""
        return list(
            self._conn.execute(
                "SELECT * FROM jobs WHERE project_id=? AND session_scope=? AND session_id=? "
                "ORDER BY started_at, id",
                (project_id, session_scope, session_id),
            )
        )

    @staticmethod
    def _validate_lease_args(*, now_s: float, lease_duration_s: float, lease_owner: str) -> None:
        if not lease_owner or len(lease_owner) > 256:
            raise ValueError("lease_owner must contain 1-256 characters")
        if not math.isfinite(now_s) or now_s < 0:
            raise ValueError("now_s must be a finite non-negative epoch timestamp")
        if (
            not math.isfinite(lease_duration_s)
            or lease_duration_s <= 0
            or lease_duration_s > JobsRepo.MAX_LEASE_DURATION_S
        ):
            raise ValueError(
                f"lease_duration_s must be finite and in (0, {JobsRepo.MAX_LEASE_DURATION_S}]"
            )

    @staticmethod
    def _validate_sha256(name: str, value: str) -> None:
        if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
            raise ValueError(f"{name} must be a lowercase SHA-256 digest")

    @staticmethod
    def _validate_error_code(error_code: str) -> None:
        if (
            not error_code
            or len(error_code) > 128
            or any(
                character not in "abcdefghijklmnopqrstuvwxyz0123456789_.-"
                for character in error_code
            )
        ):
            raise ValueError("error_code must be a normalized lowercase code")

    def claim_generation(
        self,
        *,
        project_id: str,
        task_name: str,
        idempotency_key: str,
        session_scope: str,
        session_id: str,
        action_scope: str,
        action_id: str,
        canonical_input_hash: str,
        config_hash: str,
        model_hash: str,
        source_hash: str,
        retention_owner_kind: str,
        retention_owner_id: str,
        lease_owner: str,
        now_s: float,
        lease_duration_s: float,
    ) -> LeaseClaim:
        """Create/claim one project/action job in a single writer transaction.

        Only ``pending`` and an expired pre-send ``leased`` attempt are reclaimable.
        Expired ``in_flight`` work is atomically marked ``indeterminate`` because a
        provider may have accepted the request; this method never resends it.
        """
        self._validate_lease_args(
            now_s=now_s, lease_duration_s=lease_duration_s, lease_owner=lease_owner
        )
        identity = (
            canonical_input_hash,
            config_hash,
            model_hash,
            source_hash,
            session_scope,
            session_id,
            retention_owner_kind,
            retention_owner_id,
        )
        if any(not value for value in identity):
            raise ValueError("generation identity fields must be non-empty")
        for name, value in (
            ("canonical_input_hash", canonical_input_hash),
            ("config_hash", config_hash),
            ("model_hash", model_hash),
            ("source_hash", source_hash),
        ):
            self._validate_sha256(name, value)
        job_id = _uuid()
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            self._conn.execute(
                "INSERT INTO jobs (id, project_id, task_name, idempotency_key, "
                "requested_model_id, prompt_version, config_hash, input_content_hash, "
                "session_scope, session_id, action_scope, action_id, canonical_input_hash, "
                "model_hash, source_hash, retention_owner_kind, retention_owner_id, "
                "execution_state, execution_updated_at) "
                "VALUES (?, ?, ?, ?, NULL, 's09a', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                "'pending', ?) "
                "ON CONFLICT(project_id, task_name, action_scope, action_id, idempotency_key) "
                "DO NOTHING",
                (
                    job_id,
                    project_id,
                    task_name,
                    idempotency_key,
                    config_hash,
                    canonical_input_hash,
                    session_scope,
                    session_id,
                    action_scope,
                    action_id,
                    canonical_input_hash,
                    model_hash,
                    source_hash,
                    retention_owner_kind,
                    retention_owner_id,
                    now_s,
                ),
            )
            row = self.find_scoped(
                project_id=project_id,
                task_name=task_name,
                action_scope=action_scope,
                action_id=action_id,
                idempotency_key=idempotency_key,
            )
            assert row is not None
            stored_identity = (
                row["canonical_input_hash"],
                row["config_hash"],
                row["model_hash"],
                row["source_hash"],
                row["session_scope"],
                row["session_id"],
                row["retention_owner_kind"],
                row["retention_owner_id"],
            )
            if stored_identity != identity:
                raise ValueError("job identity collision: bound hashes or scope differ")

            if row["execution_state"] == "in_flight" and row["lease_expires_at"] <= now_s:
                changed = self._conn.execute(
                    "UPDATE jobs SET execution_state='indeterminate', execution_updated_at=? "
                    "WHERE id=? AND execution_state='in_flight' AND fencing_token=? "
                    "AND lease_expires_at<=?",
                    (now_s, row["id"], row["fencing_token"], now_s),
                )
                if changed.rowcount == 1:
                    self._conn.execute(
                        "UPDATE job_execution_attempts SET state='indeterminate', "
                        "finished_at=?, updated_at=?, error_code='lease_expired_after_send' "
                        "WHERE job_id=? AND fencing_token=? AND state='in_flight'",
                        (now_s, now_s, row["id"], row["fencing_token"]),
                    )
                row = self.get(str(row["id"]))
                assert row is not None

            reclaimable = row["execution_state"] == "pending" or (
                row["execution_state"] == "leased" and row["lease_expires_at"] <= now_s
            )
            acquired = False
            if reclaimable:
                previous_token = int(row["fencing_token"])
                if row["execution_state"] == "leased":
                    self._conn.execute(
                        "UPDATE job_execution_attempts SET state='fenced', finished_at=?, "
                        "updated_at=?, error_code='lease_expired_before_send' WHERE job_id=? "
                        "AND fencing_token=? AND state='leased'",
                        (now_s, now_s, row["id"], previous_token),
                    )
                updated = self._conn.execute(
                    "UPDATE jobs SET execution_state='leased', attempt_number=attempt_number+1, "
                    "fencing_token=fencing_token+1, lease_owner=?, lease_expires_at=?, "
                    "execution_updated_at=? WHERE id=? AND fencing_token=? AND "
                    "(execution_state='pending' OR "
                    "(execution_state='leased' AND lease_expires_at<=?))",
                    (
                        lease_owner,
                        now_s + lease_duration_s,
                        now_s,
                        row["id"],
                        previous_token,
                        now_s,
                    ),
                )
                acquired = updated.rowcount == 1
                row = self.get(str(row["id"]))
                assert row is not None
                if acquired:
                    self._conn.execute(
                        "INSERT INTO job_execution_attempts (job_id, attempt_number, "
                        "fencing_token, lease_owner, state, claimed_at, lease_expires_at, "
                        "updated_at) VALUES (?, ?, ?, ?, 'leased', ?, ?, ?)",
                        (
                            row["id"],
                            row["attempt_number"],
                            row["fencing_token"],
                            lease_owner,
                            now_s,
                            now_s + lease_duration_s,
                            now_s,
                        ),
                    )
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        return LeaseClaim(
            job_id=str(row["id"]),
            acquired=acquired,
            state=str(row["execution_state"]),
            attempt_number=int(row["attempt_number"]),
            fencing_token=int(row["fencing_token"]),
        )

    def renew_lease(
        self,
        job_id: str,
        lease_owner: str,
        fencing_token: int,
        *,
        now_s: float,
        lease_duration_s: float,
    ) -> bool:
        self._validate_lease_args(
            now_s=now_s, lease_duration_s=lease_duration_s, lease_owner=lease_owner
        )
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            changed = self._conn.execute(
                "UPDATE jobs SET lease_expires_at=?, execution_updated_at=? WHERE id=? "
                "AND execution_state IN ('leased', 'in_flight') AND lease_owner=? "
                "AND fencing_token=? AND lease_expires_at>?",
                (
                    now_s + lease_duration_s,
                    now_s,
                    job_id,
                    lease_owner,
                    fencing_token,
                    now_s,
                ),
            )
            if changed.rowcount == 1:
                attempt = self._conn.execute(
                    "UPDATE job_execution_attempts SET lease_expires_at=?, updated_at=? "
                    "WHERE job_id=? AND lease_owner=? AND fencing_token=? "
                    "AND state IN ('leased', 'in_flight')",
                    (
                        now_s + lease_duration_s,
                        now_s,
                        job_id,
                        lease_owner,
                        fencing_token,
                    ),
                )
                if attempt.rowcount != 1:
                    raise sqlite3.IntegrityError("active attempt ledger missing")
            self._conn.commit()
            return changed.rowcount == 1
        except BaseException:
            self._conn.rollback()
            raise

    def mark_in_flight(
        self, job_id: str, lease_owner: str, fencing_token: int, *, now_s: float
    ) -> bool:
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            changed = self._conn.execute(
                "UPDATE jobs SET execution_state='in_flight', execution_updated_at=? WHERE id=? "
                "AND execution_state='leased' AND lease_owner=? AND fencing_token=? "
                "AND lease_expires_at>?",
                (now_s, job_id, lease_owner, fencing_token, now_s),
            )
            if changed.rowcount == 1:
                attempt = self._conn.execute(
                    "UPDATE job_execution_attempts SET state='in_flight', updated_at=? "
                    "WHERE job_id=? AND state='leased' AND lease_owner=? AND fencing_token=?",
                    (now_s, job_id, lease_owner, fencing_token),
                )
                if attempt.rowcount != 1:
                    raise sqlite3.IntegrityError("active attempt ledger missing")
            self._conn.commit()
            return changed.rowcount == 1
        except BaseException:
            self._conn.rollback()
            raise

    def reject(
        self,
        job_id: str,
        lease_owner: str,
        fencing_token: int,
        *,
        now_s: float,
        error_code: str,
    ) -> bool:
        """Reject only active pre-send work; post-send ambiguity is indeterminate."""
        self._validate_error_code(error_code)
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            changed = self._conn.execute(
                "UPDATE jobs SET execution_state='rejected', status='failed', finished_at=?, "
                "error_code=?, lease_owner=NULL, lease_expires_at=NULL, execution_updated_at=? "
                "WHERE id=? AND execution_state='leased' AND lease_owner=? AND fencing_token=? "
                "AND lease_expires_at>?",
                (str(now_s), error_code, now_s, job_id, lease_owner, fencing_token, now_s),
            )
            if changed.rowcount == 1:
                attempt = self._conn.execute(
                    "UPDATE job_execution_attempts SET state='rejected', finished_at=?, "
                    "updated_at=?, error_code=? WHERE job_id=? AND state='leased' "
                    "AND lease_owner=? AND fencing_token=?",
                    (now_s, now_s, error_code, job_id, lease_owner, fencing_token),
                )
                if attempt.rowcount != 1:
                    raise sqlite3.IntegrityError("active attempt ledger missing")
            self._conn.commit()
            return changed.rowcount == 1
        except BaseException:
            self._conn.rollback()
            raise

    def mark_indeterminate(
        self,
        job_id: str,
        lease_owner: str,
        fencing_token: int,
        *,
        now_s: float,
        error_code: str,
    ) -> bool:
        self._validate_error_code(error_code)
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            changed = self._conn.execute(
                "UPDATE jobs SET execution_state='indeterminate', status='failed', "
                "finished_at=?, error_code=?, lease_owner=NULL, lease_expires_at=NULL, "
                "execution_updated_at=? WHERE id=? AND execution_state='in_flight' "
                "AND lease_owner=? AND fencing_token=?",
                (str(now_s), error_code, now_s, job_id, lease_owner, fencing_token),
            )
            if changed.rowcount == 1:
                attempt = self._conn.execute(
                    "UPDATE job_execution_attempts SET state='indeterminate', finished_at=?, "
                    "updated_at=?, error_code=? WHERE job_id=? AND state='in_flight' "
                    "AND lease_owner=? AND fencing_token=?",
                    (now_s, now_s, error_code, job_id, lease_owner, fencing_token),
                )
                if attempt.rowcount != 1:
                    raise sqlite3.IntegrityError("active attempt ledger missing")
            self._conn.commit()
            return changed.rowcount == 1
        except BaseException:
            self._conn.rollback()
            raise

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


class GenerationResultsRepo:
    """Local, bounded S09A replay artifacts committed by an active fence only."""

    MAX_CONTENT_BYTES = 1_048_576
    MAX_METADATA_BYTES = 65_536

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def commit(
        self,
        *,
        job_id: str,
        lease_owner: str,
        fencing_token: int,
        now_s: float,
        result_content: str,
        result_metadata: dict[str, object],
    ) -> bool:
        if not math.isfinite(now_s) or now_s < 0:
            raise ValueError("now_s must be a finite non-negative epoch timestamp")
        content_bytes = result_content.encode("utf-8")
        if len(content_bytes) > self.MAX_CONTENT_BYTES:
            raise ValueError("result content exceeds the S09A bound")
        metadata_json = json.dumps(
            result_metadata, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        if len(metadata_json.encode("utf-8")) > self.MAX_METADATA_BYTES:
            raise ValueError("result metadata exceeds the S09A bound")
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            job = self._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if (
                job is None
                or job["execution_state"] != "in_flight"
                or job["lease_owner"] != lease_owner
                or int(job["fencing_token"]) != fencing_token
                or float(job["lease_expires_at"]) <= now_s
            ):
                self._conn.rollback()
                return False
            self._conn.execute(
                "INSERT INTO generation_results (id, job_id, attempt_number, fencing_token, "
                "canonical_input_hash, config_hash, model_hash, source_hash, "
                "retention_owner_kind, retention_owner_id, result_content, "
                "result_content_hash, metadata_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _uuid(),
                    job_id,
                    job["attempt_number"],
                    fencing_token,
                    job["canonical_input_hash"],
                    job["config_hash"],
                    job["model_hash"],
                    job["source_hash"],
                    job["retention_owner_kind"],
                    job["retention_owner_id"],
                    result_content,
                    hashlib.sha256(content_bytes).hexdigest(),
                    metadata_json,
                    now_s,
                ),
            )
            changed = self._conn.execute(
                "UPDATE jobs SET execution_state='succeeded', status='succeeded', "
                "finished_at=?, effective_model_id=requested_model_id, lease_owner=NULL, "
                "lease_expires_at=NULL, execution_updated_at=? WHERE id=? "
                "AND execution_state='in_flight' AND lease_owner=? AND fencing_token=? "
                "AND lease_expires_at>?",
                (str(now_s), now_s, job_id, lease_owner, fencing_token, now_s),
            )
            if changed.rowcount != 1:
                self._conn.rollback()
                return False
            attempt = self._conn.execute(
                "UPDATE job_execution_attempts SET state='succeeded', finished_at=?, "
                "updated_at=? WHERE job_id=? AND state='in_flight' AND lease_owner=? "
                "AND fencing_token=?",
                (now_s, now_s, job_id, lease_owner, fencing_token),
            )
            if attempt.rowcount != 1:
                raise sqlite3.IntegrityError("active attempt ledger missing")
            self._conn.commit()
            return True
        except sqlite3.IntegrityError:
            self._conn.rollback()
            return False
        except BaseException:
            self._conn.rollback()
            raise

    def get_live_for_job(self, job_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT r.* FROM generation_results AS r JOIN jobs AS j ON j.id=r.job_id "
            "WHERE r.job_id=? AND r.tombstoned_at IS NULL "
            "AND j.execution_state='succeeded' "
            "AND r.canonical_input_hash=j.canonical_input_hash "
            "AND r.config_hash=j.config_hash AND r.model_hash=j.model_hash "
            "AND r.source_hash=j.source_hash "
            "AND r.retention_owner_kind=j.retention_owner_kind "
            "AND r.retention_owner_id=j.retention_owner_id",
            (job_id,),
        ).fetchone()

    def purge_owner(self, owner_kind: str, owner_id: str, *, now_s: float) -> int:
        """Tombstone one retention owner and make every completed job non-replayable."""
        if not math.isfinite(now_s) or now_s < 0:
            raise ValueError("now_s must be a finite non-negative epoch timestamp")
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            job_ids = [
                str(row["job_id"])
                for row in self._conn.execute(
                    "SELECT job_id FROM generation_results WHERE retention_owner_kind=? "
                    "AND retention_owner_id=? AND tombstoned_at IS NULL",
                    (owner_kind, owner_id),
                )
            ]
            changed = self._conn.execute(
                "UPDATE generation_results SET result_content=NULL, result_content_hash=NULL, "
                "metadata_json='{}', tombstoned_at=? WHERE retention_owner_kind=? "
                "AND retention_owner_id=? AND tombstoned_at IS NULL",
                (now_s, owner_kind, owner_id),
            ).rowcount
            if job_ids:
                placeholders = ", ".join("?" for _ in job_ids)
                self._conn.execute(
                    f"UPDATE jobs SET execution_state='result_purged', execution_updated_at=? "
                    f"WHERE execution_state='succeeded' AND id IN ({placeholders})",
                    [now_s, *job_ids],
                )
            self._conn.commit()
            return changed
        except BaseException:
            self._conn.rollback()
            raise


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
