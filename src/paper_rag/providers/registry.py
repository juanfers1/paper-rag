"""One shared, provenance-aware call path for all provider transports."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from threading import Event

from paper_rag.config import (
    PARSER_VERSION,
    SAMPLING_PARAMETERS,
    AppConfig,
    ModelConfig,
    ProviderConfig,
    idempotency_key,
    stable_hash,
)
from paper_rag.db.repos import JobsRepo, ProviderCallsRepo
from paper_rag.domain.errors import UnsupportedParameterError
from paper_rag.errors import ConfigError, ProviderError
from paper_rag.providers.models import (
    GenerationRequest,
    GenerationResult,
    LLMProvider,
    TransportTimeouts,
)
from paper_rag.providers.retry import RetryPolicy

logger = logging.getLogger(__name__)


def provider_clients_cache_key(config: AppConfig) -> str:
    """Identity of state that can change a constructed provider transport.

    Task budgets and collection policy do not affect SDK clients, so using the full
    ``config_hash`` would discard healthy connection pools for request-local config
    variants. Secrets are process-frozen environment inputs and never enter this key.
    """
    return stable_hash(
        {
            "providers": {
                name: provider.model_dump(mode="json")
                for name, provider in sorted(config.providers.items())
            },
            "remote_sends_allowed": config.capabilities.remote_rag_generation,
        }
    )


@dataclass(frozen=True)
class _PreparedCall:
    model_id: str
    model: ModelConfig
    provider: ProviderConfig
    client: LLMProvider
    request: GenerationRequest
    input_hash: str
    job_key: str
    prompt_version: str
    request_fingerprint: dict[str, object]


def _estimated_cost(
    config: AppConfig,
    model_id: str,
    input_tokens: int | None,
    output_tokens: int | None,
) -> float | None:
    pricing = config.models[model_id].pricing
    if pricing is None or input_tokens is None or output_tokens is None:
        return None
    return (
        input_tokens * pricing.input_usd_per_mtok + output_tokens * pricing.output_usd_per_mtok
    ) / 1_000_000


class ProviderRegistry:
    """Resolve a logical model, call its transport, and persist every attempt.

    Clients remain transport-only. This class owns parameter validation, retries,
    idempotent job identity, token/cost accounting, and redacted provenance records.
    """

    def __init__(
        self,
        config: AppConfig,
        jobs: JobsRepo,
        calls: ProviderCallsRepo,
        clients: Mapping[str, LLMProvider],
        *,
        project_id: str,
        retry: RetryPolicy | None = None,
        prompt_version: str = "v1",
        secret_values: Iterable[str] = (),
    ):
        self._config = config
        self._jobs = jobs
        self._calls = calls
        self._clients = dict(clients)
        self._project_id = project_id
        self._retry_override = retry
        self._prompt_version = prompt_version
        self._secret_values = tuple(value for value in secret_values if value)

    @property
    def prompt_version(self) -> str:
        return self._prompt_version

    def _redact(self, text: str) -> str:
        redacted = text
        for secret in self._secret_values:
            redacted = redacted.replace(secret, "[REDACTED]")
        return redacted

    def _sanitized_error(self, error: ProviderError) -> ProviderError:
        """Return a redacted error without mutating the transport exception.

        Known provider error subclasses accept a message as their first argument. If a
        third-party subclass has a different constructor, fall back to ProviderError while
        preserving retry and status semantics. The original exception is deliberately not
        chained because its representation may contain a credential.
        """
        message = self._redact(str(error))
        try:
            sanitized = type(error)(message)
        except (TypeError, ValueError):
            sanitized = ProviderError(
                message,
                retryable=error.retryable,
                status_code=error.status_code,
            )
        sanitized.retryable = error.retryable
        sanitized.status_code = error.status_code
        return sanitized

    @staticmethod
    def _telemetry_error(error: ProviderError) -> str:
        """Bounded error summary for persistence; never includes provider/prompt text."""
        status = f" status={error.status_code}" if error.status_code is not None else ""
        return f"{type(error).__name__}{status}"

    def _prepare(self, model_id: str, request: GenerationRequest) -> _PreparedCall:
        if model_id not in self._config.models:
            raise ProviderError(f"unknown model_id '{model_id}' (not in config.models)")
        model = self._config.models[model_id]
        provider_cfg = self._config.providers[model.provider]
        client = self._clients.get(model.provider)
        if client is None:
            raise ProviderError(
                f"no client registered for provider '{model.provider}' (model '{model_id}')"
            )

        params = {**model.params, **request.params}
        unsupported = sorted(SAMPLING_PARAMETERS.intersection(params))
        if unsupported and not model.sampling_parameters:
            raise UnsupportedParameterError(
                f"model '{model_id}' does not allow sampling parameters: {unsupported}"
            )
        if request.tools and not model.tool_calling:
            raise UnsupportedParameterError(f"model '{model_id}' does not support tools")

        resolved = request.model_copy(
            update={
                "params": params,
                "max_tokens": request.max_tokens or model.max_tokens_default,
            }
        )
        request_fingerprint: dict[str, object] = {
            "task": request.task,
            "system_hash": stable_hash(request.system),
            "messages_hash": stable_hash([m.model_dump() for m in request.messages]),
            "tools_hash": stable_hash(request.tools or []),
            "metadata_hash": stable_hash(request.metadata),
        }
        default_input_hash = stable_hash(request_fingerprint)
        declared_input_hash = request.metadata.get(
            "input_content_hash",
            request.metadata.get("content_hash", default_input_hash),
        )
        input_hash = (
            declared_input_hash if isinstance(declared_input_hash, str) else default_input_hash
        )
        parser_version = request.metadata.get("parser_version", PARSER_VERSION)
        taxonomy_version = request.metadata.get("taxonomy_version", "")
        prompt_version = request.metadata.get("prompt_template_version", self._prompt_version)
        if not isinstance(prompt_version, str) or not prompt_version.strip():
            raise ConfigError("request prompt_template_version must be a non-empty string")
        job_key = idempotency_key(
            task_name=request.task,
            input_content_hash=input_hash,
            prompt_version=prompt_version,
            requested_model_id=model_id,
            generation_parameters={
                "max_tokens": resolved.max_tokens,
                "params": resolved.params,
                "timeout_s": resolved.timeout_s,
            },
            parser_version=(parser_version if isinstance(parser_version, str) else PARSER_VERSION),
            taxonomy_version=(taxonomy_version if isinstance(taxonomy_version, str) else ""),
            relevant_config_hash=self._config.config_hash,
        )
        return _PreparedCall(
            model_id=model_id,
            model=model,
            provider=provider_cfg,
            client=client,
            request=resolved,
            input_hash=input_hash,
            job_key=job_key,
            prompt_version=prompt_version,
            request_fingerprint=request_fingerprint,
        )

    def _ensure_prepared_job(self, prepared: _PreparedCall) -> tuple[str, bool]:
        return self._jobs.get_or_create(
            project_id=self._project_id,
            task_name=prepared.request.task,
            idempotency_key=prepared.job_key,
            requested_model_id=prepared.model_id,
            prompt_version=prepared.prompt_version,
            config_hash=self._config.config_hash,
            input_content_hash=prepared.input_hash,
            metadata={"request_fingerprint": prepared.request_fingerprint},
        )

    def ensure_job(self, model_id: str, request: GenerationRequest) -> tuple[str, bool]:
        """Create or locate the exact job a future ``generate`` call will use.

        Batch pipelines use this read/write checkpoint before the budget assertion. That
        allows an exhausted request to be represented as a paused job without bypassing the
        policy-controlled generation path.
        """
        return self._ensure_prepared_job(self._prepare(model_id, request))

    def generate(
        self,
        model_id: str,
        request: GenerationRequest,
        *,
        fallback_used: bool = False,
        cancel_event: Event | None = None,
    ) -> GenerationResult:
        prepared = self._prepare(model_id, request)
        model = prepared.model
        provider_cfg = prepared.provider
        client = prepared.client
        resolved = prepared.request
        execution = provider_cfg.execution
        overall_timeout_s = execution.overall_timeout_s
        if resolved.timeout_s is not None:
            overall_timeout_s = min(overall_timeout_s, resolved.timeout_s)
        retry = self._retry_override or RetryPolicy(max_attempts=execution.max_attempts)
        input_hash = prepared.input_hash
        job_id, created = self._ensure_prepared_job(prepared)
        if not created:
            row = self._jobs.get(job_id)
            if row is not None and row["status"] != "running":
                self._jobs.restart(job_id)

        attempt_latency_ms = 0

        def invoke(remaining_s: float) -> GenerationResult:
            nonlocal attempt_latency_ms
            attempt_request = resolved.model_copy(
                update={
                    "timeout_s": remaining_s,
                    "transport_timeouts": TransportTimeouts(
                        connect=min(execution.connect_timeout_s, remaining_s),
                        read=min(execution.read_timeout_s, remaining_s),
                        write=min(execution.write_timeout_s, remaining_s),
                        pool=min(execution.pool_timeout_s, remaining_s),
                    ),
                }
            )
            started = time.perf_counter()
            try:
                try:
                    return client.generate(model.model_name or model_id, attempt_request)
                except ProviderError as exc:
                    raise self._sanitized_error(exc) from None
            finally:
                attempt_latency_ms = int((time.perf_counter() - started) * 1000)

        def record_error(attempt: int, error: ProviderError, will_retry: bool) -> None:
            self._calls.insert(
                job_id=job_id,
                provider_name=model.provider,
                protocol=provider_cfg.type,
                requested_model_id=model_id,
                effective_model_id=None,
                status="error",
                input_tokens=None,
                output_tokens=None,
                estimated_cost_usd=None,
                pricing_snapshot=model.pricing.model_dump() if model.pricing else None,
                latency_ms=attempt_latency_ms,
                fallback_used=fallback_used,
                error_type=type(error).__name__,
                error_message=self._telemetry_error(error),
                request_metadata={
                    "attempt": attempt,
                    "will_retry": will_retry,
                    "input_hash": input_hash,
                    "params_hash": stable_hash(resolved.params),
                },
            )

        try:
            raw = retry.call_bounded(
                invoke,
                overall_timeout_s=overall_timeout_s,
                cancel_event=cancel_event,
                on_error=record_error,
            )
        except ProviderError as exc:
            self._jobs.finish(
                job_id,
                status="failed",
                fallback_used=fallback_used,
                error_code=type(exc).__name__,
                error_message=self._telemetry_error(exc),
            )
            raise

        effective_model_id = (
            model_id if raw.model_id == (model.model_name or model_id) else raw.model_id
        )
        cost = _estimated_cost(
            self._config,
            model_id,
            raw.input_tokens,
            raw.output_tokens,
        )
        response_metadata = {
            **raw.raw_metadata,
            "stop_reason": raw.stop_reason,
        }
        if cost is None:
            response_metadata["cost_unknown_reason"] = (
                "pricing snapshot or provider token usage unavailable"
            )
        record_id = self._calls.insert(
            job_id=job_id,
            provider_name=model.provider,
            protocol=provider_cfg.type,
            requested_model_id=model_id,
            effective_model_id=effective_model_id,
            provider_request_id=raw.provider_request_id,
            status="ok",
            input_tokens=raw.input_tokens,
            output_tokens=raw.output_tokens,
            estimated_cost_usd=cost,
            pricing_snapshot=model.pricing.model_dump() if model.pricing else None,
            latency_ms=raw.latency_ms,
            fallback_used=fallback_used,
            request_metadata={
                "input_hash": input_hash,
                "params_hash": stable_hash(resolved.params),
            },
            response_metadata=response_metadata,
        )
        self._jobs.finish(
            job_id,
            status="succeeded",
            effective_model_id=effective_model_id,
            fallback_used=fallback_used,
        )
        return raw.model_copy(
            update={
                "model_id": effective_model_id,
                "requested_model_id": model_id,
                "provider": model.provider,
                "record_id": record_id,
                "job_id": job_id,
                "estimated_cost_usd": cost,
            }
        )


def build_provider_clients(
    config: AppConfig,
    env: Mapping[str, str],
) -> dict[str, LLMProvider]:
    """Build exactly the two SDK transport families declared by the config.

    S01 (Sol amendment 1): this is the **single** production seam at which raw
    provider transports are constructed, so it is the single place each one is
    wrapped in :class:`ContainedProvider`. ``Runtime.registry()`` and the GUI's
    injected ``client_factory`` both route through here, and proof search's direct
    ``ProviderRegistry.generate()`` resolves to the wrapped client — so there is no
    production path to an unwrapped transport. ``tests/test_architecture_invariants``
    asserts the raw constructors are not reachable from anywhere else in ``src/``.

    Do **not** add a second wrapper elsewhere (notably not around the
    ``ProviderRegistry`` in ``gui/views/formalize.py``): that would double-gate and
    mislabel a registry as a transport.
    """
    from paper_rag.domain.locality import provider_is_local
    from paper_rag.providers.anthropic_client import AnthropicMessagesProvider
    from paper_rag.providers.contained import ContainedProvider, build_hardened_http_client
    from paper_rag.providers.openai_compatible import OpenAICompatibleProvider

    # Frozen once per build: validated config pins this to Literal[False], so the
    # value is always False in production. Read here rather than inside the wrapper
    # so a later mutation of the config object cannot re-open an existing client.
    remote_sends_allowed = bool(config.capabilities.remote_rag_generation)

    clients: dict[str, LLMProvider] = {}
    for name, provider in config.providers.items():
        env_name = config.api_key_env_for(name)
        api_key = env.get(env_name, "").strip()
        if provider.requires_api_key and not api_key:
            raise ConfigError(f"provider '{name}' requires environment variable {env_name}")
        # Redirects and environment proxies are disabled for every client: a
        # loopback base_url must not be able to egress via 302 or HTTP_PROXY.
        execution = provider.execution
        import httpx

        http_client = build_hardened_http_client(
            timeout=httpx.Timeout(
                timeout=execution.overall_timeout_s,
                connect=execution.connect_timeout_s,
                read=execution.read_timeout_s,
                write=execution.write_timeout_s,
                pool=execution.pool_timeout_s,
            )
        )
        raw: LLMProvider
        if provider.type == "anthropic-messages":
            raw = AnthropicMessagesProvider.from_config(
                name, provider, api_key, http_client=http_client
            )
        else:
            raw = OpenAICompatibleProvider.from_config(
                name,
                provider,
                api_key or "not-required",
                http_client=http_client,
            )
        clients[name] = ContainedProvider(
            raw,
            provider_name=name,
            is_local=provider_is_local(provider),
            remote_sends_allowed=remote_sends_allowed,
            max_concurrency_per_task=execution.max_concurrency_per_task,
            concurrency_acquire_timeout_s=execution.concurrency_acquire_timeout_s,
        )
    return clients
