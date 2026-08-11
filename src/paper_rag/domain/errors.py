"""Normalized provider error taxonomy (spec §8.2). Adapters translate SDK/HTTP errors
into these categories; nothing above the provider layer sees raw SDK exceptions."""

from paper_rag.errors import PolicyError, ProviderError


class AuthenticationError(ProviderError):
    """Missing/invalid credentials (401)."""


class PermissionDeniedError(ProviderError):
    """Authenticated but not allowed (403). Spec name: PermissionError."""


class ModelNotFoundError(ProviderError):
    """Requested model does not exist at the provider (404)."""


class RateLimitError(ProviderError):
    """Rate limited (429). Retryable."""

    def __init__(self, message: str, *, status_code: int | None = 429):
        super().__init__(message, retryable=True, status_code=status_code)


class InvalidRequestError(ProviderError):
    """Semantically invalid request (400/422). Never retried."""


class UnsupportedParameterError(ProviderError):
    """A parameter the model/config does not allow (spec §7.2: rejected BEFORE the call)."""


class ProviderUnavailableError(ProviderError):
    """Provider-side failure (5xx/529). Retryable."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message, retryable=True, status_code=status_code)


class ProviderTimeoutError(ProviderError):
    """Timeout (408 or client timeout). Retryable. Spec name: TimeoutError."""

    def __init__(self, message: str, *, status_code: int | None = 408):
        super().__init__(message, retryable=True, status_code=status_code)


class ProviderDeadlineExceededError(ProviderTimeoutError):
    """The monotonic deadline for the complete logical generation is exhausted."""

    def __init__(self, message: str = "provider generation deadline exhausted"):
        super().__init__(message)
        self.retryable = False


class ProviderCancelledError(ProviderError):
    """The caller cancelled before another bounded transport attempt began."""


class ProviderBusyError(ProviderError):
    """The provider/task concurrency partition is saturated."""

    def __init__(self, message: str = "provider task is saturated"):
        super().__init__(message, retryable=False, status_code=503)


class MalformedResponseError(ProviderError):
    """Response arrived but could not be interpreted."""


class PolicyViolationError(PolicyError):
    """A model forbidden by collection/task policy was about to be used."""


class BudgetExceededError(PolicyError):
    """Configured budget would be exceeded (spec §8.4)."""


def error_from_status(provider: str, status_code: int, message: str) -> ProviderError:
    """Map an HTTP status to the normalized category."""
    text = f"{provider}: {message} (HTTP {status_code})"
    if status_code == 401:
        return AuthenticationError(text, status_code=status_code)
    if status_code == 403:
        return PermissionDeniedError(text, status_code=status_code)
    if status_code == 404:
        return ModelNotFoundError(text, status_code=status_code)
    if status_code == 408:
        return ProviderTimeoutError(text)
    if status_code == 429:
        return RateLimitError(text)
    if status_code in (400, 422):
        return InvalidRequestError(text, status_code=status_code)
    if status_code >= 500 or status_code == 529:
        return ProviderUnavailableError(text, status_code=status_code)
    return ProviderError(text, status_code=status_code)
