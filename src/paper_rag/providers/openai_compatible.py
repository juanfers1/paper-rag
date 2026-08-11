"""OpenAI-compatible chat-completions client (ADR-005): OpenCode Go, OpenAI,
OpenRouter, local servers. Transport only."""

import logging
import time
from typing import Any

import openai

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


class OpenAICompatibleProvider:
    def __init__(self, provider_name: str, client: Any):
        """``client`` is an ``openai.OpenAI`` instance or a test fake with the same
        ``.chat.completions.create`` surface."""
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
    ) -> "OpenAICompatibleProvider":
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
        return cls(provider_name, openai.OpenAI(**kwargs))

    def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
        start = time.perf_counter()
        messages = [{"role": "system", "content": request.system}] + [
            {"role": message.role, "content": message.content} for message in request.messages
        ]
        kwargs: dict[str, Any] = {
            "model": model_id,
            "messages": messages,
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
            resp = self._client.chat.completions.create(**kwargs)
        except ProviderError:
            raise  # already classified (test fakes)
        except openai.APITimeoutError as exc:
            raise ProviderTimeoutError(f"{self._provider_name} request timed out") from exc
        except openai.APIConnectionError as exc:
            raise ProviderUnavailableError(f"{self._provider_name} connection error") from exc
        except openai.APIStatusError as exc:
            raise error_from_status(self._provider_name, exc.status_code, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - transport boundary
            raise ProviderError(f"{self._provider_name} call failed: {exc}") from exc
        latency_ms = int((time.perf_counter() - start) * 1000)
        try:
            choice = resp.choices[0]
        except (AttributeError, IndexError, TypeError) as exc:
            raise MalformedResponseError(
                f"{self._provider_name} returned a malformed response"
            ) from exc
        usage = getattr(resp, "usage", None)
        raw_tool_calls = getattr(choice.message, "tool_calls", None) or []
        tool_calls = [
            call.model_dump(mode="json") if hasattr(call, "model_dump") else dict(call)
            for call in raw_tool_calls
        ]
        return GenerationResult(
            text=choice.message.content or "",
            model_id=getattr(resp, "model", model_id) or model_id,
            requested_model_id=model_id,
            provider=self._provider_name,
            input_tokens=getattr(usage, "prompt_tokens", None),
            output_tokens=getattr(usage, "completion_tokens", None),
            stop_reason=choice.finish_reason or "",
            latency_ms=latency_ms,
            record_id=0,  # filled by the registry (shared call path)
            provider_request_id=getattr(resp, "id", None),
            tool_calls=tool_calls,
            raw_metadata={
                "system_fingerprint": getattr(resp, "system_fingerprint", None),
            },
        )
