# Runbook — S02B storage permission migration

Applies after the S02B card merges. One-time per machine that has pre-S02B local data. New
files are created private automatically; this runbook only tightens what already exists.

## What it changes

Application-owned entries under the config root only: the SQLite DB and `-wal`/`-shm`
sidecars, the chroma tree, the raw-PDF tree, and `.env` — directories to `0700`, files to
`0600`. Paths configured absolute outside the config root (e.g. an external raw-PDF folder or
Lean project) are reported as external and **never** chmodded. File contents are never read or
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
