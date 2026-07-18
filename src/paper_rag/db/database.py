"""SQLite connection + migration runner (ADR-003)."""

import logging
import sqlite3
from pathlib import Path

logger = logging.getLogger(__name__)

_DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"


class Database:
    """Owns one SQLite connection and applies numbered SQL migrations in order.

    Applied migration ids are recorded in ``schema_migrations``; applied files are
    never edited — schema changes are new migration files (plan §0.4.4).
    """

    def __init__(self, path: Path, migrations_dir: Path | None = None):
        self.path = path
        self.migrations_dir = (
            migrations_dir if migrations_dir is not None else (_DEFAULT_MIGRATIONS_DIR)
        )
        self._conn: sqlite3.Connection | None = None

    def connect(self) -> sqlite3.Connection:
        if self._conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")
            self._conn = conn
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def migrate(self) -> list[str]:
        """Apply pending migrations in filename order; return newly applied ids."""
        conn = self.connect()
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "id TEXT PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT (datetime('now')))"
        )
        applied = {row["id"] for row in conn.execute("SELECT id FROM schema_migrations")}
        newly: list[str] = []
        for sql_file in sorted(self.migrations_dir.glob("*.sql")):
            mig_id = sql_file.stem
            if mig_id in applied:
                continue
            logger.info("applying migration %s", mig_id)
            with conn:  # one transaction per migration
                conn.executescript(sql_file.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (id) VALUES (?)", (mig_id,))
            newly.append(mig_id)
        return newly
