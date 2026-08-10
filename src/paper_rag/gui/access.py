"""ADR-037 — Private-collection visibility gate (pure functions).

Surface control, not per-identity authorization (no auth under PR-5). ``private``
collections are excluded from default listings/pickers and queryable only after an
explicit opt-in; ``project``/``public`` are listed within the active project. Existence
(DB row) and visibility (config) are checked separately in ``assert_collection_accessible``
so an unknown name is rejected as a config error distinct from a visibility refusal.

``visible_collections`` is config-only: ``ensure_bootstrap`` guarantees every configured
collection has a DB row, so the config is the source of truth for listings. The per-name
existence check in ``assert_collection_accessible`` uses
``CollectionsRepo.get_by_project_and_name`` (S07/ADR-043; project-scoped, never the
unscoped ``get_by_name``) and is the right place to defend against a stale config/DB
mismatch on the query path.
"""

from __future__ import annotations

from paper_rag.config import AppConfig
from paper_rag.db import CollectionsRepo
from paper_rag.errors import ConfigError


def visible_collections(
    config: AppConfig,
    *,
    include_private: bool = False,
) -> list[str]:
    """Collection names visible in listings/pickers, in config order.

    Private collections are excluded unless ``include_private`` is true.
    """
    visible: list[str] = []
    for name, coll in config.collections.items():
        if coll.visibility == "private" and not include_private:
            continue
        visible.append(name)
    return visible


def assert_collection_accessible(
    name: str | None,
    *,
    config: AppConfig,
    repo: CollectionsRepo,
    allow_private: bool,
    project_id: str,
) -> None:
    """Raise ``ConfigError`` if ``name`` is unknown (config or DB) or private without opt-in.

    ``None`` and ``"default"`` (the configured default collection) are always accepted; the
    engine resolves them. Mirrors the CLI's ``CollectionsRepo.get_by_project_and_name`` +
    ``AppConfig.collections`` seam at ``cli.py:_collection_id``.

    ``project_id`` is required (S07/ADR-043): the existence check uses
    ``get_by_project_and_name``, never ``get_by_name``, so a same-named collection that
    belongs to a *different* project can never be resolved here -- it fails closed as
    "unknown collection," identical to a name that does not exist at all. This is the
    same unscoped-lookup class of fix S03/ADR-042 made for the data-plane resolver.
    """
    if name is None or name == "default":
        return
    if name not in config.collections:
        raise ConfigError(f"unknown collection '{name}'")
    if repo.get_by_project_and_name(project_id, name) is None:
        raise ConfigError(f"unknown collection '{name}'")
    coll = config.collections[name]
    if coll.visibility == "private" and not allow_private:
        raise ConfigError(
            f"collection '{name}' is private; explicit opt-in is required to query it"
        )
