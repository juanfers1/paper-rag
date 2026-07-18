-- Reproducibility fields required by spec §11.2/§11.5. Kept in a new migration
-- because numbered migrations are append-only once published (ADR-003).

ALTER TABLE evaluation_runs ADD COLUMN split TEXT NOT NULL DEFAULT 'dev';
ALTER TABLE evaluation_runs ADD COLUMN git_commit TEXT NOT NULL DEFAULT 'unknown';
ALTER TABLE evaluation_runs ADD COLUMN effective_models_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE evaluation_runs ADD COLUMN input_hashes_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE evaluation_runs ADD COLUMN retrieval_context_ids_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE evaluation_runs ADD COLUMN usage_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE evaluation_runs ADD COLUMN estimated_cost_usd REAL;
ALTER TABLE evaluation_runs ADD COLUMN latency_ms INTEGER;
