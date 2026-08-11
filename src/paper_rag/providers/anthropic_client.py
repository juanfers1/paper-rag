"""Anthropic Messages client (ADR-005). Transport only — no retries, no fallback."""

import logging
import time
from typing import Any

import anthropic

from paper_rag.config import ProviderConfig
from paper_rag.domain.errors import (
    MalformedResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    error_from_status,
)
from paper_rag.errors import ProviderError
from paper_rag.providers.models import GenerationRequest, GenerationResult

logger = logging.getLogger(__name__)


class AnthropicMessagesProvider:
    def __init__(self, provider_name: str, client: Any):
        """``client`` is an ``anthropic.Anthropic`` instance or a test fake with the
        same ``.messages.create`` surface (ADR-008: fakes injected, no SDK patching)."""
        self._provider_name = provider_name
        self._client = client

    @classmethod
    def from_config(
        cls,
        provider_name: str,
        cfg: ProviderConfig,
        api_key: str,
        *,
        http_client: Any | None = None,
    ) -> "AnthropicMessagesProvider":
        """Construct the SDK transport.

        ``http_client`` is supplied by ``build_provider_clients`` and disables
        redirect-following and environment-derived proxies (S01, Sol amendment 4),
        so a loopback ``base_url`` cannot egress via a 302 or ``HTTP_PROXY``.
        """
        # S08: SDK retries are disabled. ProviderRegistry owns the only retry loop.
        kwargs: dict[str, Any] = {"api_key": api_key, "max_retries": 0}
        if cfg.base_url:
            kwargs["base_url"] = cfg.base_url
        if http_client is not None:
            kwargs["http_client"] = http_client
        return cls(provider_name, anthropic.Anthropic(**kwargs))

    def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
        start = time.perf_counter()
        kwargs: dict[str, Any] = {
            "model": model_id,
            "system": request.system,
            "messages": [
                {"role": message.role, "content": message.content} for message in request.messages
            ],
            "max_tokens": request.max_tokens,
            **request.params,
        }
        if request.tools:
            kwargs["tools"] = request.tools
        if request.transport_timeouts is not None:
            import httpx

            timeout = request.transport_timeouts
            kwargs["timeout"] = httpx.Timeout(
                timeout=request.timeout_s,
                connect=timeout.connect,
                read=timeout.read,
                write=timeout.write,
                pool=timeout.pool,
            )
        elif request.timeout_s is not None:
            kwargs["timeout"] = request.timeout_s
        try:
            resp = self._client.messages.create(
                **kwargs,
            )
        except ProviderError:
            raise  # already classified (test fakes)
        except anthropic.APITimeoutError as exc:
            raise ProviderTimeoutError(f"{self._provider_name} request timed out") from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderUnavailableError(f"{self._provider_name} connection error") from exc
        except anthropic.APIStatusError as exc:
            raise error_from_status(self._provider_name, exc.status_code, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - transport boundary
            raise ProviderError(f"anthropic call failed: {exc}") from exc
        latency_ms = int((time.perf_counter() - start) * 1000)
        try:
            blocks = list(resp.content)
            text = "".join(
                getattr(block, "text", "")
                for block in blocks
                if getattr(block, "type", "text") == "text"
            )
            tool_calls = [
                {
                    "id": getattr(block, "id", None),
                    "name": getattr(block, "name", None),
                    "input": getattr(block, "input", {}),
                }
                for block in blocks
                if getattr(block, "type", "") == "tool_use"
            ]
            usage = resp.usage
        except (AttributeError, TypeError) as exc:
            raise MalformedResponseError(
                f"{self._provider_name} returned a malformed response"
            ) from exc
        return GenerationResult(
            text=text,
            model_id=getattr(resp, "model", model_id) or model_id,
            requested_model_id=model_id,
            provider=self._provider_name,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            stop_reason=resp.stop_reason or "",
            latency_ms=latency_ms,
            record_id=0,  # filled by the registry (shared call path)
            provider_request_id=getattr(resp, "id", None),
            tool_calls=tool_calls,
            raw_metadata={"response_type": getattr(resp, "type", "message")},
        )
