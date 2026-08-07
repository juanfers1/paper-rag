"""Bootstrap (spec §5.1): default local user, project, and config-declared collections."""

import json
import sqlite3
import uuid

from paper_rag.config import AppConfig

DEFAULT_USER_NAME = "local"
DEFAULT_PROJECT_NAME = "default"
DEFAULT_COLLECTION_NAME = "default"


def ensure_bootstrap(conn: sqlite3.Connection, config: AppConfig) -> dict[str, str]:
    """Idempotently create the default user/project and sync config collections.

    Returns {"user_id", "project_id", "default_collection_id"}.
    """
    user = conn.execute(
        "SELECT id FROM users WHERE display_name=?", (DEFAULT_USER_NAME,)
    ).fetchone()
    with conn:
        if user is None:
            user_id = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO users (id, display_name) VALUES (?, ?)",
                (user_id, DEFAULT_USER_NAME),
            )
        else:
            user_id = str(user["id"])

        project = conn.execute(
            "SELECT id FROM projects WHERE user_id=? AND name=?",
            (user_id, DEFAULT_PROJECT_NAME),
        ).fetchone()
        if project is None:
            project_id = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO projects (id, user_id, name, description) VALUES (?, ?, ?, ?)",
                (project_id, user_id, DEFAULT_PROJECT_NAME, "default local project"),
            )
        else:
            project_id = str(project["id"])

        names = [DEFAULT_COLLECTION_NAME, *config.collections.keys()]
        for name in names:
            ccfg = config.collections.get(name)
            row = conn.execute(
                "SELECT id FROM collections WHERE project_id=? AND name=?",
                (project_id, name),
            ).fetchone()
            # A truthy check here would collapse an explicit deny-all `[]` to SQL NULL
            # (unrestricted) -- `[]` and unset/None are different policies (ADR-042):
            # `is not None` preserves the distinction the config schema already makes
            # (`CollectionConfig.allowed_models: list[str] | None = None`).
            allowed_models = (
                json.dumps(ccfg.allowed_models)
                if ccfg and ccfg.allowed_models is not None
                else None
            )
            allowed_ret = (
                json.dumps(ccfg.allowed_retention_classes)
                if ccfg and ccfg.allowed_retention_classes is not None
                else None
            )
            visibility = ccfg.visibility if ccfg else "private"
            if row is None:
                conn.execute(
                    "INSERT INTO collections (id, project_id, name, owner_user_id, visibility, "
                    "allowed_models_json, allowed_retention_classes_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        uuid.uuid4().hex,
                        project_id,
                        name,
                        user_id,
                        visibility,
                        allowed_models,
                        allowed_ret,
                    ),
                )
            else:
                conn.execute(
                    "UPDATE collections SET visibility=?, allowed_models_json=?, "
                    "allowed_retention_classes_json=?, updated_at=datetime('now') WHERE id=?",
                    (visibility, allowed_models, allowed_ret, row["id"]),
                )

    default_coll = conn.execute(
        "SELECT id FROM collections WHERE project_id=? AND name=?",
        (project_id, DEFAULT_COLLECTION_NAME),
    ).fetchone()
    return {
        "user_id": user_id,
        "project_id": project_id,
        "default_collection_id": str(default_coll["id"]),
    }
