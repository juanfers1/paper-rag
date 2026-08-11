"""Shared transport contract for both protocol adapters (spec §13.3)."""

from types import SimpleNamespace

import pytest

from paper_rag.config import AppConfig
from paper_rag.domain.errors import (
    AuthenticationError,
    InvalidRequestError,
    ModelNotFoundError,
    PermissionDeniedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitError,
    error_from_status,
)
from paper_rag.providers.anthropic_client import AnthropicMessagesProvider
from paper_rag.providers.models import GenerationRequest, Message
from paper_rag.providers.openai_compatible import OpenAICompatibleProvider
from paper_rag.providers.registry import build_provider_clients


class _AnthropicTransport:
    def __init__(self) -> None:
        self.messages = self
        self.kwargs: dict = {}

    def create(self, **kwargs):  # type: ignore[no-untyped-def]
        self.kwargs = kwargs
        return SimpleNamespace(
            id="msg_123",
            model="resolved-model",
            type="message",
            content=[SimpleNamespace(type="text", text="normalized answer")],
            usage=SimpleNamespace(input_tokens=11, output_tokens=7),
            stop_reason="end_turn",
        )


class _OpenAICompletions:
    def __init__(self) -> None:
        self.kwargs: dict = {}

    def create(self, **kwargs):  # type: ignore[no-untyped-def]
        self.kwargs = kwargs
        return SimpleNamespace(
            id="chatcmpl_123",
            model="resolved-model",
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="normalized answer", tool_calls=[]),
                    finish_reason="stop",
                )
            ],
            usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7),
            system_fingerprint="fp_test",
        )


class _OpenAITransport:
    def __init__(self) -> None:
        self.completions = _OpenAICompletions()
        self.chat = SimpleNamespace(completions=self.completions)


@pytest.fixture(params=["anthropic", "openai"])
def transport_case(request):  # type: ignore[no-untyped-def]
    if request.param == "anthropic":
        transport = _AnthropicTransport()
        return AnthropicMessagesProvider("anthropic", transport), transport
    transport = _OpenAITransport()
    return OpenAICompatibleProvider("openai", transport), transport.completions


def test_both_clients_normalize_the_same_contract(transport_case) -> None:  # type: ignore[no-untyped-def]
    provider, transport = transport_case
    result = provider.generate(
        "requested-model",
        GenerationRequest(
            task="ask",
            system="system",
            messages=[Message(role="user", content="question")],
            max_tokens=128,
            params={"temperature": 0.2},
            timeout_s=4,
        ),
    )
    assert result.text == "normalized answer"
    assert result.model_id == "resolved-model"
    assert result.requested_model_id == "requested-model"
    assert result.input_tokens == 11 and result.output_tokens == 7
    assert result.provider_request_id
    assert transport.kwargs["model"] == "requested-model"
    assert transport.kwargs["timeout"] == 4
    assert transport.kwargs["temperature"] == 0.2


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (400, InvalidRequestError),
        (401, AuthenticationError),
        (403, PermissionDeniedError),
        (404, ModelNotFoundError),
        (408, ProviderTimeoutError),
        (429, RateLimitError),
        (503, ProviderUnavailableError),
    ],
)
def test_http_errors_are_normalized(status: int, error_type: type[Exception]) -> None:
    assert isinstance(error_from_status("provider", status, "failure"), error_type)


def test_missing_openai_usage_remains_unknown() -> None:
    transport = _OpenAITransport()
    original = transport.completions.create

    def without_usage(**kwargs):  # type: ignore[no-untyped-def]
        response = original(**kwargs)
        response.usage = None
        return response

    transport.completions.create = without_usage  # type: ignore[method-assign]
    result = OpenAICompatibleProvider("local", transport).generate(
        "model",
        GenerationRequest(
            task="ask",
            system="system",
            messages=[Message(role="user", content="question")],
            max_tokens=20,
        ),
    )
    assert result.input_tokens is None and result.output_tokens is None


def test_openai_compatible_base_url_is_configurable(tmp_path) -> None:  # type: ignore[no-untyped-def]
    path = tmp_path / "config.yaml"
    path.write_text(
        """
providers:
  local: {type: openai-compatible, base_url: http://127.0.0.1:9999/custom, requires_api_key: false}
models:
  local/model: {provider: local, retention_class: local-only}
tasks:
  ask: {models: [local/model]}
"""
    )
    clients = build_provider_clients(AppConfig.load(path, env={}), {})
    # S01: build_provider_clients now returns ContainedProvider wrappers, so the raw
    # SDK transport is reached through .inner (see providers/contained.py).
    assert str(clients["local"].inner._client.base_url) == "http://127.0.0.1:9999/custom/"


@pytest.mark.parametrize(
    ("module_name", "constructor_name", "provider_type"),
    [
        ("paper_rag.providers.openai_compatible", "OpenAI", "openai-compatible"),
        ("paper_rag.providers.anthropic_client", "Anthropic", "anthropic-messages"),
    ],
)
def test_sdk_clients_are_constructed_with_retries_disabled(
    monkeypatch: pytest.MonkeyPatch,
    module_name: str,
    constructor_name: str,
    provider_type: str,
) -> None:
    captured: dict = {}

    def constructor(**kwargs):  # type: ignore[no-untyped-def]
        captured.update(kwargs)
        return object()

    module = __import__(module_name, fromlist=["sdk"])
    sdk = module.openai if provider_type == "openai-compatible" else module.anthropic
    monkeypatch.setattr(sdk, constructor_name, constructor)
    config = AppConfig.model_validate(
        {
            "providers": {
                "local": {
                    "type": provider_type,
                    "base_url": "http://127.0.0.1:9999/v1",
                    "requires_api_key": False,
                }
            },
            "models": {"local/model": {"provider": "local", "retention_class": "local-only"}},
            "tasks": {"ask": {"models": ["local/model"]}},
        }
    )
    provider_cfg = config.providers["local"]
    if provider_type == "openai-compatible":
        OpenAICompatibleProvider.from_config("local", provider_cfg, "unused")
    else:
        AnthropicMessagesProvider.from_config("local", provider_cfg, "unused")
    assert captured["max_retries"] == 0
