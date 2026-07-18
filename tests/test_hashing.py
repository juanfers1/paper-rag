"""spec §13.5 — idempotency key stability and sensitivity."""

from paper_rag.config.hashing import idempotency_key, stable_hash

BASE = dict(
    task_name="segment",
    input_content_hash="c" * 64,
    prompt_version="p1",
    requested_model_id="anthropic/sonnet",
    generation_parameters={"temperature": 0.2, "max_tokens": 800},
    relevant_config_hash="h" * 64,
)


def test_same_input_and_config_same_key() -> None:
    assert idempotency_key(**BASE) == idempotency_key(**BASE)


def test_prompt_change_changes_key() -> None:
    assert idempotency_key(**BASE) != idempotency_key(**{**BASE, "prompt_version": "p2"})


def test_model_change_changes_key() -> None:
    assert idempotency_key(**BASE) != idempotency_key(
        **{**BASE, "requested_model_id": "local/llama"}
    )


def test_parameter_change_changes_key() -> None:
    assert idempotency_key(**BASE) != idempotency_key(
        **{**BASE, "generation_parameters": {"temperature": 0.9, "max_tokens": 800}}
    )


def test_config_change_changes_key() -> None:
    assert idempotency_key(**BASE) != idempotency_key(**{**BASE, "relevant_config_hash": "x" * 64})


def test_map_order_does_not_change_key() -> None:
    reordered = {"max_tokens": 800, "temperature": 0.2}
    assert idempotency_key(**BASE) == idempotency_key(
        **{**BASE, "generation_parameters": reordered}
    )


def test_stable_hash_is_order_insensitive_and_nested() -> None:
    a = {"x": {"b": 2, "a": 1}, "y": [1, 2]}
    b = {"y": [1, 2], "x": {"a": 1, "b": 2}}
    assert stable_hash(a) == stable_hash(b)
    assert stable_hash(a) != stable_hash({"x": {"a": 1, "b": 3}, "y": [1, 2]})
