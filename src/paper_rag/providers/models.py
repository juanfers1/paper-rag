"""Provider request/result models and transport protocol (spec §8.1)."""

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str


class TransportTimeouts(BaseModel):
    """Per-attempt HTTPX timeout phases, already clamped to the logical deadline."""

    model_config = ConfigDict(extra="forbid")

    connect: float = Field(gt=0)
    read: float = Field(gt=0)
    write: float = Field(gt=0)
    pool: float = Field(gt=0)


class GenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: str
    system: str
    messages: list[Message]
    # 0 means "use the model's max_tokens_default from config" (resolved in the registry).
    max_tokens: int = Field(default=0, ge=0)
    params: dict[str, Any] = Field(default_factory=dict)
    tools: list[dict[str, Any]] | None = None
    timeout_s: float | None = Field(default=None, gt=0)
    transport_timeouts: TransportTimeouts | None = None
    # Metadata is provenance-only. Callers must not put prompt/content in it.
    metadata: dict[str, Any] = Field(default_factory=dict)


class GenerationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    text: str
    model_id: str
    requested_model_id: str
    provider: str
    input_tokens: int | None
    output_tokens: int | None
    stop_reason: str
    latency_ms: int
    record_id: int  # persisted generation record (set by the shared call path)
    job_id: str | None = None
    provider_request_id: str | None = None
    structured_output: Any | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    estimated_cost_usd: float | None = None
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class LLMProvider(Protocol):
    """Transport-only clients: no retries, no fallback, no task config (ADR-005).

    ``model_id`` arrives fully resolved (the provider-side model name); the shared
    registry rewrites identifiers and fills persistence fields.
    """

    def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult: ...
