from pathlib import Path

import pytest

from paper_rag.config import AppConfig
from paper_rag.db import Database, JobsRepo, ProviderCallsRepo, ensure_bootstrap
from paper_rag.domain.errors import RateLimitError, UnsupportedParameterError
from paper_rag.providers import GenerationRequest, GenerationResult, Message, ProviderRegistry
from paper_rag.providers.retry import RetryPolicy

CONFIG = """
providers:
  fake: {type: openai-compatible, base_url: http://example.invalid/v1, requires_api_key: false}
models:
  fake/model:
    provider: fake
    model_name: upstream-model
    retention_class: zero-retention
    sampling_parameters: false
    pricing: {input_usd_per_mtok: 2.0, output_usd_per_mtok: 8.0}
tasks:
  ask: {models: [fake/model]}
"""


class FakeProvider:
    def __init__(self, failures: int = 0, effective_model: str = "upstream-model") -> None:
        self.failures = failures
        self.effective_model = effective_model
        self.calls = 0

    def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
        self.calls += 1
        if self.calls <= self.failures:
            raise RateLimitError("try later")
        return GenerationResult(
            text="answer",
            model_id=self.effective_model,
            requested_model_id=model_id,
            provider="fake",
            input_tokens=10,
            output_tokens=5,
            stop_reason="stop",
            latency_ms=3,
            record_id=0,
            provider_request_id="req-1",
        )


@pytest.fixture
def registry_parts(tmp_path: Path):  # type: ignore[no-untyped-def]
    config_path = tmp_path / "config.yaml"
    config_path.write_text(CONFIG)
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "db.sqlite3")
    database.migrate()
    ids = ensure_bootstrap(database.connect(), config)
    return config, database, ids


def _request(**changes) -> GenerationRequest:  # type: ignore[no-untyped-def]
    values = {
        "task": "ask",
        "system": "system",
        "messages": [Message(role="user", content="question")],
    }
    values.update(changes)
    return GenerationRequest(**values)


def test_registry_persists_each_retry_attempt(registry_parts) -> None:  # type: ignore[no-untyped-def]
    config, database, ids = registry_parts
    fake = FakeProvider(failures=1)
    calls = ProviderCallsRepo(database.connect())
    registry = ProviderRegistry(
        config,
        JobsRepo(database.connect()),
        calls,
        {"fake": fake},
        project_id=ids["project_id"],
        retry=RetryPolicy(max_attempts=2, base_delay_s=0, jitter=0),
    )
    result = registry.generate("fake/model", _request())
    rows = calls.list_for_job(result.job_id)
    assert [row["status"] for row in rows] == ["error", "ok"]
    assert rows[0]["error_type"] == "RateLimitError"
    assert result.estimated_cost_usd == pytest.approx(0.00006)
    assert result.record_id == rows[1]["id"]


def test_unsupported_parameters_are_rejected_before_transport(registry_parts) -> None:  # type: ignore[no-untyped-def]
    config, database, ids = registry_parts
    fake = FakeProvider()
    registry = ProviderRegistry(
        config,
        JobsRepo(database.connect()),
        ProviderCallsRepo(database.connect()),
        {"fake": fake},
        project_id=ids["project_id"],
    )
    with pytest.raises(UnsupportedParameterError, match="temperature"):
        registry.generate("fake/model", _request(params={"temperature": 0.7}))
    assert fake.calls == 0


def test_effective_model_mismatch_is_preserved(registry_parts) -> None:  # type: ignore[no-untyped-def]
    config, database, ids = registry_parts
    registry = ProviderRegistry(
        config,
        JobsRepo(database.connect()),
        ProviderCallsRepo(database.connect()),
        {"fake": FakeProvider(effective_model="different-upstream-model")},
        project_id=ids["project_id"],
    )
    result = registry.generate("fake/model", _request())
    assert result.requested_model_id == "fake/model"
    assert result.model_id == "different-upstream-model"


def test_request_prompt_template_version_rekeys_and_is_persisted(registry_parts) -> None:  # type: ignore[no-untyped-def]
    config, database, ids = registry_parts
    jobs = JobsRepo(database.connect())
    registry = ProviderRegistry(
        config,
        jobs,
        ProviderCallsRepo(database.connect()),
        {"fake": FakeProvider()},
        project_id=ids["project_id"],
        prompt_version="hint_v1",
    )
    first, _ = registry.ensure_job(
        "fake/model",
        _request(
            metadata={
                "input_content_hash": "same-input",
                "prompt_template_version": "hint_v1_n1",
            }
        ),
    )
    second, _ = registry.ensure_job(
        "fake/model",
        _request(
            metadata={
                "input_content_hash": "same-input",
                "prompt_template_version": "hint_v1_n2",
            }
        ),
    )
    assert first != second
    assert jobs.get(first)["prompt_version"] == "hint_v1_n1"
    assert jobs.get(second)["prompt_version"] == "hint_v1_n2"


def test_secret_is_redacted_from_error_and_persistence(registry_parts) -> None:  # type: ignore[no-untyped-def]
    config, database, ids = registry_parts
    secret = "sk-do-not-log-this"

    class LeakyProvider(FakeProvider):
        def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
            raise RateLimitError(f"request failed with credential {secret}")

    calls = ProviderCallsRepo(database.connect())
    registry = ProviderRegistry(
        config,
        JobsRepo(database.connect()),
        calls,
        {"fake": LeakyProvider()},
        project_id=ids["project_id"],
        retry=RetryPolicy(max_attempts=1),
        secret_values=[secret],
    )
    with pytest.raises(RateLimitError) as caught:
        registry.generate("fake/model", _request(metadata={"private": secret}))
    assert secret not in str(caught.value)
    persisted = (
        database.connect()
        .execute("SELECT error_message, request_metadata_json FROM provider_calls")
        .fetchone()
    )
    assert secret not in persisted["error_message"]
    assert secret not in persisted["request_metadata_json"]


def test_secret_redaction_does_not_mutate_transport_exception(registry_parts) -> None:  # type: ignore[no-untyped-def]
    config, database, ids = registry_parts
    secret = "sk-immutable-source"
    original = RateLimitError(f"credential={secret}")

    class SameErrorProvider(FakeProvider):
        def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
            raise original

    registry = ProviderRegistry(
        config,
        JobsRepo(database.connect()),
        ProviderCallsRepo(database.connect()),
        {"fake": SameErrorProvider()},
        project_id=ids["project_id"],
        retry=RetryPolicy(max_attempts=1),
        secret_values=[secret],
    )
    with pytest.raises(RateLimitError) as caught:
        registry.generate("fake/model", _request())
    assert caught.value is not original
    assert secret not in str(caught.value)
    assert secret in str(original)


def test_retry_telemetry_never_persists_provider_or_prompt_text(registry_parts) -> None:  # type: ignore[no-untyped-def]
    config, database, ids = registry_parts
    prompt_fragment = "PRIVATE-PROMPT-FRAGMENT"

    class EchoingProvider(FakeProvider):
        def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
            raise RateLimitError(f"provider echoed {prompt_fragment}")

    registry = ProviderRegistry(
        config,
        JobsRepo(database.connect()),
        ProviderCallsRepo(database.connect()),
        {"fake": EchoingProvider()},
        project_id=ids["project_id"],
        retry=RetryPolicy(max_attempts=1),
    )
    with pytest.raises(RateLimitError, match=prompt_fragment):
        registry.generate("fake/model", _request())
    persisted = database.connect().execute(
        "SELECT error_message FROM provider_calls UNION ALL "
        "SELECT error_message FROM jobs WHERE error_message IS NOT NULL"
    )
    messages = [str(row["error_message"]) for row in persisted]
    assert messages == ["RateLimitError status=429", "RateLimitError status=429"]
    assert all(prompt_fragment not in message for message in messages)
