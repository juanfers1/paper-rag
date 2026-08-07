"""Exception hierarchy (ADR-010). Library code raises; only the CLI catches-and-renders."""


class PaperRagError(Exception):
    """Base class for all paper-rag errors."""


class ConfigError(PaperRagError):
    """Invalid or unloadable configuration."""


class CollectionScopeError(ConfigError):
    """A ``CollectionScope`` could not be resolved (ADR-042).

    Raised for a missing ``project_id``, an unknown or ambiguous collection selector, or a
    ``collection_id`` that belongs to a different project than claimed. Deliberately does not
    distinguish "does not exist" from "exists but not in this project" in its message, so it
    cannot be used to enumerate collection identity across projects. Never raised in place of a
    silent fallback to ``None``, ``"default"``, or any other implicit scope.
    """


class ProviderError(PaperRagError):
    """A provider call failed at the transport level.

    ``retryable`` signals whether a RetryPolicy may retry the call.
    """

    def __init__(self, message: str, *, retryable: bool = False, status_code: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code


class PolicyError(PaperRagError):
    """The policy engine could not produce or complete a routing decision."""


class IngestError(PaperRagError):
    """A PDF could not be ingested."""


class EvalError(PaperRagError):
    """Golden-set import or evaluation run failed."""


class CardError(PaperRagError):
    """Technique-card extraction or validation failed."""


class SocraticError(PaperRagError):
    """A Socratic session or hint request violated its persisted contract."""


class FormalizationError(PaperRagError):
    """A statement-formalization session violated its persisted contract or sandbox policy."""


class LeanToolchainError(FormalizationError):
    """The pinned Lean/Mathlib toolchain is absent or does not match the recorded identity.

    Raised by the sandbox when it refuses to run rather than compile against an unknown or
    unpinned toolchain (ADR-030); a compiled result must never be attributable to a Lean
    version other than the one actually present on the host.
    """
