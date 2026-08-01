# Runbook — S02B storage permission migration

Applies after the S02B card merges. One-time per machine that has pre-S02B local data. New
files are created private automatically; this runbook only tightens what already exists.

## What it changes

Application-owned entries configured with relative YAML paths under the config root: the SQLite
DB and `-wal`/`-shm` sidecars, chroma, raw-PDF, golden, and report trees, plus `.env` — directories
to `0700`, files to `0600`. Absolute YAML paths are operator-owned external storage and are
**never** audited or chmodded, even if they happen to be located beneath the config root. Relative
paths that escape the root are refused with a configuration error. File contents are never read or
printed by any storage command.

## Procedure

```bash
# 1. Back up first (cheap, local).
cp data/paper_rag.sqlite3 data/paper_rag.sqlite3.bak-s02b

# 2. See the current state. Exit 1 means refusal-class findings exist.
paper-rag storage audit

# 3. Dry-run: prints every planned chmod, changes nothing.
paper-rag storage migrate-permissions --dry-run

# 4. Apply, then verify.
paper-rag storage migrate-permissions
paper-rag storage audit          # expect: "storage audit clean"

# 5. Confirm the app still opens its data, then remove the backup.
paper-rag list-papers
rm data/paper_rag.sqlite3.bak-s02b
```

## Semantics to know

- Normal commands **warn** (stderr) on group/other-readable sensitive files and **refuse** on
  foreign ownership or group/other-writable ones. The two `storage` commands bypass that
  startup gate on purpose — they are the remediation path.
- A refusal on `.env` or the DB usually means the file's mode was widened by an external tool;
  investigate before tightening (`ls -l` the path; nothing sensitive is shown by the audit).
- Non-POSIX platforms: storage commands are no-ops beyond reporting; modes are not enforced.
