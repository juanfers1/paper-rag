"""SQLite connection + migration runner (ADR-003, ADR-043)."""

import contextlib
import logging
import sqlite3
from collections.abc import Iterator
from pathlib import Path

from paper_rag.storage import create_private_file, ensure_private_dir

logger = logging.getLogger(__name__)

_DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"

#: Applied to every connection this module opens (S07/ADR-043): foreign keys on, WAL
#: journal mode, and an *explicit* busy_timeout so waiting-under-contention is an
#: intentional, tested guarantee rather than an accident of the driver's own
#: ``timeout=`` default.
_DEFAULT_BUSY_TIMEOUT_MS = 5000


class Database:
    """Owns migrations and hands out configured SQLite connections (ADR-003, ADR-043).

    Two legitimate connection scopes exist:

    - ``connect()``: one cached, process-lifetime connection, for the CLI's single
      invocation and for ``migrate()``. Unchanged by S07.
    - ``connection()`` / ``new_connection()``: a fresh, independent connection per
      call, for one HTTP request or one explicit unit of work (ADR-043). This is what
      S07 adds so concurrent requests stop sharing one connection object.

    Every connection either scope produces is configured identically via
    ``_configure``: ``row_factory = sqlite3.Row``, ``PRAGMA foreign_keys=ON``,
    ``PRAGMA journal_mode=WAL``, ``PRAGMA busy_timeout=<busy_timeout_ms>``.

    ``check_same_thread`` defaults to ``True`` (safe default: a connection touched
    only by the thread that opened it). The GUI no longer needs ``False`` -- once
    every request owns a private ``connection()``-scoped connection, there is no
    legitimate reason to share one connection across threads (ADR-043).
    """

    def __init__(
        self,
        path: Path,
        migrations_dir: Path | None = None,
        *,
        check_same_thread: bool = True,
        private_parent: bool = True,
        busy_timeout_ms: int = _DEFAULT_BUSY_TIMEOUT_MS,
    ):
        if busy_timeout_ms <= 0:
            raise ValueError(f"busy_timeout_ms must be a positive integer, got {busy_timeout_ms!r}")
        self.path = path
        self.migrations_dir = (
            migrations_dir if migrations_dir is not None else (_DEFAULT_MIGRATIONS_DIR)
        )
        self._conn: sqlite3.Connection | None = None
        self._check_same_thread = check_same_thread
        self._private_parent = private_parent
        self._busy_timeout_ms = busy_timeout_ms

    def _ensure_file(self) -> None:
        # S02B: the data directory is owner-only and the DB file is created 0o600
        # *before* SQLite opens it, so the mode never races the umask; the -wal/-shm
        # sidecars inherit the main file's permissions.
        if self._private_parent:
            ensure_private_dir(self.path.parent)
        create_private_file(self.path, private_parent=False)

    def _configure(self, conn: sqlite3.Connection) -> sqlite3.Connection:
        """Apply the one shared connection contract (ADR-043) to a freshly opened
        connection. Every connection this module hands out -- cached or per-call --
        goes through this exact function; there is no second path that could drift."""
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(f"PRAGMA busy_timeout={self._busy_timeout_ms}")
        return conn

    def new_connection(self) -> sqlite3.Connection:
        """Open and configure a brand-new, independent connection (ADR-043).

        Callers own the returned connection's lifecycle: close it deterministically
        themselves, or prefer :meth:`connection` which does this for you.

        If configuration (any ``PRAGMA`` in ``_configure``) raises, the connection
        that was already opened by ``sqlite3.connect`` must not leak: ``connection()``
        never reaches its own ``try/finally`` in that case, because this method itself
        raises before returning (S07 fix, Sol PR #19 review point 3). Close it here on
        any configuration failure and re-raise the original error unchanged.
        """
        self._ensure_file()
        conn = sqlite3.connect(self.path, check_same_thread=self._check_same_thread)
        try:
            return self._configure(conn)
        except BaseException:
            conn.close()
            raise

    @contextlib.contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """One request/unit-of-work-scoped connection (ADR-043).

        Closes deterministically on every exit path -- normal return, any raised
        exception (including ``asyncio.CancelledError``, which propagates through
        this ``finally`` exactly like any other exception), and cancellation.
        """
        conn = self.new_connection()
        try:
            yield conn
        finally:
            conn.close()

    def connect(self) -> sqlite3.Connection:
        """The cached, process-lifetime connection (CLI single-invocation use, and
        ``migrate()``). Unchanged in contract by S07 beyond gaining the same
        ``_configure`` PRAGMAs as every other connection this module opens."""
        if self._conn is None:
            self._conn = self.new_connection()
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
            try:
                with conn:  # one transaction per migration
                    conn.executescript(sql_file.read_text(encoding="utf-8"))
                    # A table rebuild may temporarily disable FK enforcement inside its
                    # script. Never record it as applied until enforcement is restored and
                    # every surviving reference has been checked (S09A / ADR-045).
                    conn.execute("PRAGMA foreign_keys=ON")
                    if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
                        raise RuntimeError(f"migration {mig_id} left foreign keys disabled")
                    violations = conn.execute("PRAGMA foreign_key_check").fetchall()
                    if violations:
                        raise RuntimeError(
                            f"migration {mig_id} introduced foreign-key violations: {violations!r}"
                        )
                    conn.execute("INSERT INTO schema_migrations (id) VALUES (?)", (mig_id,))
            finally:
                # Also restore the connection after a script failure before handing it back
                # to a caller for diagnostics/retry.
                if conn.in_transaction:
                    conn.rollback()
                conn.execute("PRAGMA foreign_keys=ON")
            newly.append(mig_id)
        return newly
