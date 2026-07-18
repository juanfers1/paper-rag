from pathlib import Path

import pytest

from paper_rag.config import AppConfig
from paper_rag.domain.errors import BudgetExceededError, PolicyViolationError
from paper_rag.errors import ProviderError
from paper_rag.policy import PolicyEngine, generate_with_policy
from paper_rag.providers import GenerationRequest, GenerationResult, Message

CONFIG = """
providers:
  remote: {type: openai-compatible, base_url: https://example.invalid/v1, requires_api_key: false}
  local: {type: openai-compatible, base_url: http://localhost:8000/v1, requires_api_key: false}
models:
  remote/basic:
    provider: remote
    retention_class: required-30-days
    tool_calling: false
    structured_output: false
    pricing: {input_usd_per_mtok: 100.0, output_usd_per_mtok: 100.0}
  remote/capable:
    provider: remote
    retention_class: zero-retention
    tool_calling: true
    tool_execution: true
    structured_output: true
  local/model:
    provider: local
    retention_class: local-only
tasks:
  ask: {models: [remote/basic, local/model]}
  structured: {models: [remote/basic, remote/capable], require_structured_output: true}
  expensive: {models: [remote/basic], max_cost_per_request_usd: 0.000001}
  tools: {models: [remote/basic, remote/capable], require_tool_calling: true}
  evaluation: {fallback_disabled: true}
collections:
  local-only: {allowed_retention_classes: [local-only]}
  remote-zdr:
    allowed_models: ["remote/*"]
    allowed_retention_classes: [zero-retention]
    require_zdr: false
  must-zdr: {allowed_models: ["remote/*"], require_zdr: true}
"""


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    path = tmp_path / "config.yaml"
    path.write_text(CONFIG)
    return AppConfig.load(path, env={})


class StubRegistry:
    def __init__(self, error: Exception | None = None) -> None:
        self.models: list[str] = []
        self.error = error

    def generate(
        self,
        model_id: str,
        request: GenerationRequest,
        *,
        fallback_used: bool = False,
    ) -> GenerationResult:
        self.models.append(model_id)
        if self.error:
            raise self.error
        return GenerationResult(
            text="ok",
            model_id=model_id,
            requested_model_id=model_id,
            provider="stub",
            input_tokens=1,
            output_tokens=1,
            stop_reason="stop",
            latency_ms=1,
            record_id=1,
        )


def request(task: str = "ask", max_tokens: int = 8) -> GenerationRequest:
    return GenerationRequest(
        task=task,
        system="system",
        messages=[Message(role="user", content="question")],
        max_tokens=max_tokens,
    )


def test_collection_policy_is_applied_before_routing(config: AppConfig) -> None:
    decision = PolicyEngine(config).decide("ask", "local-only")
    assert decision.chain == ["local/model"]
    assert not decision.fallback_allowed


def test_local_only_collection_rejects_remote_override(config: AppConfig) -> None:
    with pytest.raises(PolicyViolationError, match="retention class"):
        PolicyEngine(config).decide(
            "evaluation",
            "local-only",
            requested_model_id="remote/capable",
        )


def test_capabilities_filter_candidates_before_selection(config: AppConfig) -> None:
    decision = PolicyEngine(config).decide("structured")
    assert decision.chain == ["remote/capable"]


def test_tool_calling_requirement_filters_incapable_model(config: AppConfig) -> None:
    assert PolicyEngine(config).decide("tools").chain == ["remote/capable"]


def test_zdr_requirement_rejects_models_without_declared_support(config: AppConfig) -> None:
    with pytest.raises(PolicyViolationError, match="requires ZDR"):
        PolicyEngine(config).decide("ask", "must-zdr")


def test_evaluation_is_single_model_without_fallback(config: AppConfig) -> None:
    decision = PolicyEngine(config).decide(
        "evaluation",
        requested_model_id="remote/capable",
    )
    assert decision.chain == ["remote/capable"]
    assert not decision.fallback_allowed


def test_budget_is_checked_before_provider(config: AppConfig) -> None:
    registry = StubRegistry()
    with pytest.raises(BudgetExceededError):
        generate_with_policy(
            PolicyEngine(config),
            registry,  # type: ignore[arg-type]
            "expensive",
            request("expensive", max_tokens=100),
        )
    assert registry.models == []


def test_provider_failure_does_not_trigger_pr0_fallback(config: AppConfig) -> None:
    registry = StubRegistry(ProviderError("down", retryable=True))
    with pytest.raises(ProviderError):
        generate_with_policy(
            PolicyEngine(config),
            registry,  # type: ignore[arg-type]
            "ask",
            request(),
        )
    assert registry.models == ["remote/basic"]


def test_no_allowed_candidate_never_reaches_provider(config: AppConfig) -> None:
    registry = StubRegistry()
    with pytest.raises(PolicyViolationError):
        generate_with_policy(
            PolicyEngine(config),
            registry,  # type: ignore[arg-type]
            "structured",
            request("structured"),
            collection="local-only",
        )
    assert registry.models == []
