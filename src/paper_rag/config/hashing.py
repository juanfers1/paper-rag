"""Deterministic hashing (spec §6): canonical JSON, stable hashes, idempotency keys."""

import hashlib
import json
from collections.abc import Mapping
from typing import Any

PARSER_VERSION = "v0"  # bumped when ingest/chunking semantics change


def canonical_json(obj: Any) -> str:
    """Deterministic serialization: sorted keys, no whitespace, UTF-8 stable."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def stable_hash(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def generation_parameters_hash(params: Mapping[str, Any]) -> str:
    return stable_hash(dict(params))


def idempotency_key(
    *,
    task_name: str,
    input_content_hash: str,
    prompt_version: str,
    requested_model_id: str,
    generation_parameters: Mapping[str, Any],
    parser_version: str = PARSER_VERSION,
    taxonomy_version: str = "",
    relevant_config_hash: str = "",
) -> str:
    """spec §6: the key depends on task, input, parser, prompt, model, params,
    taxonomy and config — never on content alone. Serialization is deterministic,
    so equivalent maps in different order produce the same key."""
    return stable_hash(
        {
            "task_name": task_name,
            "input_content_hash": input_content_hash,
            "parser_version": parser_version,
            "prompt_version": prompt_version,
            "requested_model_id": requested_model_id,
            "generation_parameters_hash": generation_parameters_hash(generation_parameters),
            "taxonomy_version_or_empty": taxonomy_version,
            "relevant_config_hash": relevant_config_hash,
        }
    )
