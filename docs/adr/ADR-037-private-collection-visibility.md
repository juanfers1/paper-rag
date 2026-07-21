# ADR-037 — Private-collection visibility enforcement

Status: accepted (PR-5). Owner decision §Q2.

`CollectionConfig.visibility` (`private|project|public`) is defined in config (spec §7) but
is enforced nowhere today. The GUI introduces a single reusable gate in `gui/access.py`:

- `private` collections are **excluded from default listings and pickers** and are queryable
  only after an **explicit opt-in selection** (`include_private=True` / `allow_private=True`);
- `project` and `public` collections are listed within the active project.

The gate is a pair of pure functions (`visible_collections`, `assert_collection_accessible`)
reused by every route and adoptable by the CLI later, never re-derived per template. Existence
(DB row) and visibility (config) are checked separately in `assert_collection_accessible`, so
an unknown name is rejected as a config error distinct from a visibility refusal — mirroring
the CLI's `CollectionsRepo.get_by_name` + `AppConfig.collections` seam.

Under single-user/no-auth this is **surface control, not per-identity authorization** —
documented as such. It hides private collections from accidental selection; it does not
pretend to authenticate a viewer. Real authorization waits for auth (out of scope, §1).
