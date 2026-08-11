"""Absolute monotonic deadlines for the reusable synchronous HTTP transport.

HTTPX's four timeout phases are inactivity limits. They deliberately reset after
progress, so a peer can defeat them by slowly dripping bytes. S08 adds this lower
network boundary: one timer closes only the streams used by the current logical
attempt at its absolute deadline. The surrounding shared connection pool remains
open for unrelated provider/task partitions and later requests.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

import httpcore
import httpx


@dataclass
class DeadlineBudget:
    deadline: float
    clock: Callable[[], float]
    expired: threading.Event = field(default_factory=threading.Event)
    _streams: set[httpcore.NetworkStream] = field(default_factory=set)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def remaining(self) -> float:
        return self.deadline - self.clock()

    def clamp(self, timeout: float | None, error: type[Exception]) -> float:
        remaining = self.remaining()
        if remaining <= 0 or self.expired.is_set():
            raise error("provider transport deadline exhausted")
        return remaining if timeout is None else min(timeout, remaining)

    def register(self, stream: httpcore.NetworkStream) -> None:
        with self._lock:
            if self.expired.is_set():
                stream.close()
                return
            self._streams.add(stream)

    def expire(self) -> None:
        self.expired.set()
        with self._lock:
            # Close while holding the registry lock. Response release first clears
            # the set under this same lock, so a deadline can never copy an active
            # stream, then race and close it after the pool lends it to another call.
            for stream in self._streams:
                try:
                    stream.close()
                except Exception:  # noqa: BLE001 - best-effort deadline interrupt
                    pass
            self._streams.clear()

    def release_streams(self) -> None:
        """Disarm network interruption before a completed response returns to the pool."""
        with self._lock:
            self._streams.clear()


_ACTIVE_BUDGET: ContextVar[DeadlineBudget | None] = ContextVar(
    "paper_rag_provider_deadline",
    default=None,
)


@contextlib.contextmanager
def transport_deadline(
    timeout_s: float,
    *,
    clock: Callable[[], float],
) -> Iterator[DeadlineBudget]:
    """Install one absolute budget for synchronous HTTP operations in this context."""
    budget = DeadlineBudget(deadline=clock() + timeout_s, clock=clock)
    token = _ACTIVE_BUDGET.set(budget)
    timer = threading.Timer(timeout_s, budget.expire)
    timer.daemon = True
    timer.start()
    try:
        yield budget
    finally:
        timer.cancel()
        _ACTIVE_BUDGET.reset(token)


class DeadlineNetworkStream(httpcore.NetworkStream):
    """Clamp every socket operation and make the stream interruptible at deadline."""

    def __init__(self, inner: httpcore.NetworkStream) -> None:
        self._inner = inner

    @staticmethod
    def _budget() -> DeadlineBudget | None:
        return _ACTIVE_BUDGET.get()

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        budget = self._budget()
        if budget is None:
            return self._inner.read(max_bytes, timeout)
        budget.register(self._inner)
        try:
            result = self._inner.read(
                max_bytes,
                budget.clamp(timeout, httpcore.ReadTimeout),
            )
        except Exception:
            if budget.expired.is_set() or budget.remaining() <= 0:
                raise httpcore.ReadTimeout("provider transport deadline exhausted") from None
            raise
        if budget.expired.is_set() or budget.remaining() <= 0:
            raise httpcore.ReadTimeout("provider transport deadline exhausted")
        return result

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        budget = self._budget()
        if budget is None:
            self._inner.write(buffer, timeout)
            return
        budget.register(self._inner)
        try:
            self._inner.write(
                buffer,
                budget.clamp(timeout, httpcore.WriteTimeout),
            )
        except Exception:
            if budget.expired.is_set() or budget.remaining() <= 0:
                raise httpcore.WriteTimeout("provider transport deadline exhausted") from None
            raise
        if budget.expired.is_set() or budget.remaining() <= 0:
            raise httpcore.WriteTimeout("provider transport deadline exhausted")

    def close(self) -> None:
        self._inner.close()

    def start_tls(
        self,
        ssl_context: Any,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        budget = self._budget()
        if budget is None:
            return DeadlineNetworkStream(
                self._inner.start_tls(ssl_context, server_hostname, timeout)
            )
        budget.register(self._inner)
        try:
            stream = self._inner.start_tls(
                ssl_context,
                server_hostname,
                budget.clamp(timeout, httpcore.ConnectTimeout),
            )
        except Exception:
            if budget.expired.is_set() or budget.remaining() <= 0:
                raise httpcore.ConnectTimeout("provider transport deadline exhausted") from None
            raise
        if budget.expired.is_set() or budget.remaining() <= 0:
            stream.close()
            raise httpcore.ConnectTimeout("provider transport deadline exhausted")
        return DeadlineNetworkStream(stream)

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)


class DeadlineNetworkBackend(httpcore.NetworkBackend):
    """Delegate socket creation while applying the active attempt's remaining budget."""

    def __init__(self, inner: httpcore.NetworkBackend | None = None) -> None:
        self._inner = inner or httpcore.SyncBackend()

    @staticmethod
    def _timeout(timeout: float | None) -> float | None:
        budget = _ACTIVE_BUDGET.get()
        return timeout if budget is None else budget.clamp(timeout, httpcore.ConnectTimeout)

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        stream = self._inner.connect_tcp(
            host,
            port,
            self._timeout(timeout),
            local_address,
            socket_options,
        )
        return DeadlineNetworkStream(stream)

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        stream = self._inner.connect_unix_socket(
            path,
            self._timeout(timeout),
            socket_options,
        )
        return DeadlineNetworkStream(stream)

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


class DeadlineResponseStream(httpx.SyncByteStream):
    """Release a completed response's sockets before the pool can reuse them."""

    def __init__(self, inner: httpx.SyncByteStream, budget: DeadlineBudget) -> None:
        self._inner = inner
        self._budget = budget

    def __iter__(self) -> Iterator[bytes]:
        yield from self._inner

    def close(self) -> None:
        self._budget.release_streams()
        self._inner.close()


class DeadlineHTTPTransport(httpx.HTTPTransport):
    """HTTPX transport whose reusable pool uses deadline-aware network streams."""

    def __init__(self) -> None:
        # HTTPTransport.handle_request/close are intentionally reused. HTTPX 0.28.1
        # is frozen in both platform locks; this constructor contract is pinned by
        # the real slow-drip regression rather than assumed from an unpinned SDK.
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(verify=True, trust_env=False),
            max_connections=None,
            max_keepalive_connections=None,
            keepalive_expiry=5.0,
            http1=True,
            http2=False,
            retries=0,
            network_backend=DeadlineNetworkBackend(),
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = super().handle_request(request)
        budget = _ACTIVE_BUDGET.get()
        if budget is not None:
            assert isinstance(response.stream, httpx.SyncByteStream)
            response.stream = DeadlineResponseStream(response.stream, budget)
        return response
