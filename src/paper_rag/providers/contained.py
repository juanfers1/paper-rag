"""S01 transport-boundary containment for provider clients (Sol amendments 1, 4, 6).

``ContainedProvider`` wraps a raw SDK transport and refuses every non-loopback
``.generate()`` **before the inner transport is touched**. It is applied exactly
once, at the single production construction seam
``providers.registry.build_provider_clients``. Wrapping anywhere else (for
example around the ``ProviderRegistry`` in ``gui/views/formalize.py``) would
duplicate the gate and misdescribe the wrapped object, which is why Sol rejected
that design.

**Posture (amendment 6).** S01 blocks *all* non-loopback provider sends, not only
calls already known to carry retrieved excerpts. A caller cannot escape by
labelling its request "non-RAG": the refusal is decided by the endpoint's
locality, not the task name. Abstentions are unaffected because they perform no
transport send at all.

**Why the wrapper carries gate state.** ``assert_remote_rag_allowed(config)``
cannot be called from a wrapper that only knows ``inner`` and ``is_local`` — it
has no config. The gate value is therefore read once at construction time and
frozen into the wrapper, so a live config object cannot be mutated underneath an
already-built client.

**Why locality alone is not enough.** A ``http://127.0.0.1`` base URL still
egresses if the SDK follows a 302 to a public host, or honours ``HTTP_PROXY``
from the environment. ``build_hardened_http_client`` disables both for every
client this module builds.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from paper_rag.domain.capabilities import _REMOTE_RAG_EXIT, CapabilityDisabled
from paper_rag.domain.errors import ProviderBusyError, ProviderDeadlineExceededError
from paper_rag.errors import ProviderError
from paper_rag.providers.deadline import DeadlineHTTPTransport, transport_deadline
from paper_rag.providers.models import (
    GenerationRequest,
    GenerationResult,
    LLMProvider,
    TransportTimeouts,
)


def build_hardened_http_client(*, timeout: Any | None = None) -> Any:
    """Return an ``httpx.Client`` that cannot redirect or proxy its way off-host.

    - ``follow_redirects=False``: a loopback endpoint answering ``302`` with a
      public ``Location`` cannot move the request off this machine.
    - ``trust_env=False``: ``HTTP_PROXY``/``HTTPS_PROXY``/``ALL_PROXY`` and
      ``.netrc`` are ignored, so an environment-derived proxy cannot become the
      real peer for a nominally loopback URL.

    ``httpx`` is a hard runtime dependency of both the ``openai`` and
    ``anthropic`` SDKs, so importing it here adds no new dependency.
    """
    import httpx

    return httpx.Client(
        follow_redirects=False,
        trust_env=False,
        timeout=timeout,
        transport=DeadlineHTTPTransport(),
    )


class ContainedProvider:
    """Transport wrapper that fails closed on any non-loopback send.

    Satisfies the ``LLMProvider`` protocol, so it is a drop-in for the raw client
    everywhere the registry resolves a transport — including the direct
    ``.generate()`` that proof search performs through a ``ProviderRegistry``.
    """

    def __init__(
        self,
        inner: LLMProvider,
        *,
        provider_name: str,
        is_local: bool,
        remote_sends_allowed: bool,
        max_concurrency_per_task: int = 4,
        concurrency_acquire_timeout_s: float = 0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Freeze the containment decision at construction time.

        :param inner: the raw SDK transport being contained.
        :param provider_name: config key, used only in the refusal message.
        :param is_local: result of ``domain.locality.provider_is_local`` for this
            provider. Computed by the caller so the classifier stays single-sourced.
        :param remote_sends_allowed: the frozen value of
            ``config.capabilities.remote_rag_generation`` at build time. Pinned to
            ``Literal[False]`` in validated config, so production always passes
            ``False``; the parameter exists so the wrapper is honest about which
            gate governs it rather than silently hard-coding a refusal.
        """
        self._inner = inner
        self._provider_name = provider_name
        self._is_local = is_local
        self._remote_sends_allowed = remote_sends_allowed
        self._max_concurrency_per_task = max_concurrency_per_task
        self._concurrency_acquire_timeout_s = concurrency_acquire_timeout_s
        self._clock = clock
        self._semaphores: dict[str, threading.BoundedSemaphore] = {}
        self._semaphores_lock = threading.Lock()

    @property
    def inner(self) -> LLMProvider:
        """The wrapped transport. Exposed for architecture tests only."""
        return self._inner

    @property
    def provider_name(self) -> str:
        return self._provider_name

    @property
    def is_local(self) -> bool:
        return self._is_local

    def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
        """Refuse non-loopback sends before delegating to the inner transport.

        The ordering matters and is the property the containment tests assert:
        when the endpoint is remote, ``self._inner`` is never referenced, so a
        recording spy installed *as the inner transport* stays at zero calls.
        """
        if self._is_local or self._remote_sends_allowed:
            admission_started = self._clock()
            with self._semaphores_lock:
                semaphore = self._semaphores.setdefault(
                    request.task,
                    threading.BoundedSemaphore(self._max_concurrency_per_task),
                )
            admission_timeout = self._concurrency_acquire_timeout_s
            if request.timeout_s is not None:
                admission_timeout = min(admission_timeout, request.timeout_s)
            acquired = semaphore.acquire(timeout=admission_timeout)
            if not acquired:
                if (
                    request.timeout_s is not None
                    and request.timeout_s <= self._concurrency_acquire_timeout_s
                ):
                    raise ProviderDeadlineExceededError()
                raise ProviderBusyError(
                    f"provider '{self._provider_name}' task '{request.task}' is saturated"
                )
            try:
                send_request = request
                if request.timeout_s is not None:
                    remaining = request.timeout_s - (self._clock() - admission_started)
                    if remaining <= 0:
                        raise ProviderDeadlineExceededError()
                    updates: dict[str, Any] = {"timeout_s": remaining}
                    if request.transport_timeouts is not None:
                        timeout = request.transport_timeouts
                        updates["transport_timeouts"] = TransportTimeouts(
                            connect=min(timeout.connect, remaining),
                            read=min(timeout.read, remaining),
                            write=min(timeout.write, remaining),
                            pool=min(timeout.pool, remaining),
                        )
                    send_request = request.model_copy(update=updates)
                if send_request.timeout_s is None:
                    return self._inner.generate(model_id, send_request)
                with transport_deadline(send_request.timeout_s, clock=self._clock) as budget:
                    try:
                        result = self._inner.generate(model_id, send_request)
                    except ProviderError:
                        if budget.expired.is_set() or budget.remaining() <= 0:
                            raise ProviderDeadlineExceededError() from None
                        raise
                    if budget.expired.is_set() or budget.remaining() <= 0:
                        raise ProviderDeadlineExceededError()
                    return result
            finally:
                semaphore.release()
        raise CapabilityDisabled(
            f"provider transport send to non-loopback endpoint '{self._provider_name}'",
            exit_chain=_REMOTE_RAG_EXIT,
        )
