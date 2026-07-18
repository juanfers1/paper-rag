"""Bounded, jittered retry wrapper (ADR-005). Retries only retryable ProviderErrors."""

import logging
import random
import time
from collections.abc import Callable
from typing import TypeVar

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
    ):
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        self.max_attempts = max_attempts
        self.base_delay_s = base_delay_s
        self.max_delay_s = max_delay_s
        self.jitter = jitter
        self._sleep = sleep
        self._rng = rng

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
                    "retryable provider error (attempt %d/%d, sleeping %.2fs): %s",
                    attempt,
                    self.max_attempts,
                    delay,
                    exc,
                )
                self._sleep(max(0.0, delay))
                attempt += 1
