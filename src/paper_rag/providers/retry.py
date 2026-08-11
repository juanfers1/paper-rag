"""Bounded, jittered retry wrapper (ADR-005). Retries only retryable ProviderErrors."""

import logging
import random
import time
from collections.abc import Callable
from threading import Event
from typing import TypeVar

from paper_rag.domain.errors import ProviderCancelledError, ProviderDeadlineExceededError
from paper_rag.errors import ProviderError

logger = logging.getLogger(__name__)

T = TypeVar("T")


class RetryPolicy:
    def __init__(
        self,
        max_attempts: int = 3,
        base_delay_s: float = 0.5,
        max_delay_s: float = 8.0,
        jitter: float = 0.25,
        sleep: Callable[[float], None] = time.sleep,
        rng: Callable[[], float] = random.random,
        clock: Callable[[], float] = time.monotonic,
    ):
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        self.max_attempts = max_attempts
        self.base_delay_s = base_delay_s
        self.max_delay_s = max_delay_s
        self.jitter = jitter
        self._sleep = sleep
        self._rng = rng
        self._clock = clock

    def call(
        self,
        fn: Callable[[], T],
        *,
        on_error: Callable[[int, ProviderError, bool], None] | None = None,
    ) -> T:
        attempt = 1
        while True:
            try:
                return fn()
            except ProviderError as exc:
                will_retry = exc.retryable and attempt < self.max_attempts
                if on_error is not None:
                    on_error(attempt, exc, will_retry)
                if not will_retry:
                    raise
                delay = min(self.max_delay_s, self.base_delay_s * (2 ** (attempt - 1)))
                delay *= 1 + self.jitter * (self._rng() * 2 - 1)
                logger.warning(
                    "retryable provider error (attempt %d/%d, sleeping %.2fs, type=%s)",
                    attempt,
                    self.max_attempts,
                    delay,
                    type(exc).__name__,
                )
                self._sleep(max(0.0, delay))
                attempt += 1

    def call_bounded(
        self,
        fn: Callable[[float], T],
        *,
        overall_timeout_s: float,
        cancel_event: Event | None = None,
        on_error: Callable[[int, ProviderError, bool], None] | None = None,
    ) -> T:
        """Call with one absolute monotonic deadline across sends and backoffs.

        ``fn`` receives the remaining logical budget immediately before its send.
        Backoff never begins unless it fits strictly inside that budget. Cancellation
        is cooperative: an in-flight bounded send completes, then no later attempt starts.
        """
        deadline = self._clock() + overall_timeout_s
        attempt = 1
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise ProviderCancelledError("provider generation cancelled")
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise ProviderDeadlineExceededError()
            try:
                result = fn(remaining)
                if self._clock() >= deadline:
                    raise ProviderDeadlineExceededError()
                return result
            except ProviderError as exc:
                now = self._clock()
                cancelled = cancel_event is not None and cancel_event.is_set()
                delay = min(self.max_delay_s, self.base_delay_s * (2 ** (attempt - 1)))
                delay *= 1 + self.jitter * (self._rng() * 2 - 1)
                delay = max(0.0, delay)
                remaining_after_attempt = deadline - now
                deadline_allows_retry = remaining_after_attempt > delay
                will_retry = (
                    exc.retryable
                    and attempt < self.max_attempts
                    and not cancelled
                    and deadline_allows_retry
                )
                if on_error is not None:
                    on_error(attempt, exc, will_retry)
                if cancelled:
                    raise ProviderCancelledError("provider generation cancelled") from None
                if remaining_after_attempt <= 0:
                    raise ProviderDeadlineExceededError() from None
                if exc.retryable and attempt < self.max_attempts and not deadline_allows_retry:
                    raise ProviderDeadlineExceededError() from None
                if not will_retry:
                    raise
                logger.warning(
                    "retryable provider error (attempt %d/%d, sleeping %.2fs, type=%s)",
                    attempt,
                    self.max_attempts,
                    delay,
                    type(exc).__name__,
                )
                self._sleep(delay)
                attempt += 1
