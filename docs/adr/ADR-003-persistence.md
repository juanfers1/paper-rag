# ADR-003 — Persistence

Status: accepted (PR-0)

Stdlib `sqlite3` with a thin repository layer. No ORM. Migrations are numbered SQL files in `migrations/` (`0001_init.sql`, …) applied in order by a small runner that records applied versions in a `schema_migrations` table. Rationale: zero magic, easy for any agent to read, spec §5 satisfied without Alembic/SQLAlchemy. Connections use `PRAGMA foreign_keys=ON` and WAL mode.
