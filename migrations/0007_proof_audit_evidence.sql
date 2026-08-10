-- S05 / ADR-052: append-only, fail-closed proof-audit evidence.
-- Historical compiler runs are explicitly audit-incomplete; absence is never inferred clean.

ALTER TABLE compiler_runs ADD COLUMN compiler_attempt_id TEXT;
ALTER TABLE compiler_runs ADD COLUMN compiled_artifact_hash TEXT;
ALTER TABLE compiler_runs ADD COLUMN audit_status TEXT NOT NULL DEFAULT 'incomplete'
    CHECK (audit_status IN (
        'complete', 'incomplete', 'malformed', 'duplicate', 'conflicting', 'truncated'
    ));
ALTER TABLE compiler_runs ADD COLUMN audit_format_version TEXT;
ALTER TABLE compiler_runs ADD COLUMN audit_envelope_json TEXT;
ALTER TABLE compiler_runs ADD COLUMN audit_attempt_id TEXT;
ALTER TABLE compiler_runs ADD COLUMN audit_target_declaration TEXT;
ALTER TABLE compiler_runs ADD COLUMN audit_submitted_source_hash TEXT;
ALTER TABLE compiler_runs ADD COLUMN audit_compiled_source_hash TEXT;
ALTER TABLE compiler_runs ADD COLUMN audit_compiled_artifact_hash TEXT;
ALTER TABLE compiler_runs ADD COLUMN audit_toolchain_id TEXT;

CREATE INDEX idx_compiler_runs_compiler_attempt
    ON compiler_runs (compiler_attempt_id);
CREATE INDEX idx_compiler_runs_audit_attempt
    ON compiler_runs (audit_attempt_id);
