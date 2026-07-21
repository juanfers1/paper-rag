"""ADR-039 — Cost preview helpers for the two-step preview -> confirm flow.

``preview_generation`` builds a ``CostPreview`` from a routed model chain without making
any provider call: ``estimate_usd`` is the sum of ``PolicyEngine.estimate_request_cost``
across the chain, or ``None`` if any model lacks a declared ``PricingSnapshot`` (spec §8.4:
never invent prices). The preview is informational; the existing cost caps (ADR-035) still
bind at the engine.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from paper_rag.config import AppConfig
from paper_rag.policy import PolicyEngine
from paper_rag.providers import GenerationRequest


class CostPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: str
    model_chain: list[str]
    estimate_usd: float | None
    will_run: str


def _routed_chain(config: AppConfig, *, task: str) -> list[str]:
    task_config = config.tasks.get(task)
    if task_config is None:
        return []
    return list(task_config.models)


def preview_generation(
    task: str,
    request: GenerationRequest,
    *,
    config: AppConfig,
    engine: PolicyEngine,
) -> CostPreview:
    """Build a cost preview for ``task`` / ``request`` without any provider call.

    ``will_run`` is a short, human-readable description of the action the confirm step
    would perform (e.g. ``"ask: fusion retrieval + 1 model call"``); callers compose it
    from the surface context. ``request`` is accepted so the estimate reflects the actual
    prompt size, even though no call is made.
    """
    chain = _routed_chain(config, task=task)
    total: float = 0.0
    estimate: float | None = total
    for model_id in chain:
        per_model = engine.estimate_request_cost(model_id, request)
        if per_model is None:
            estimate = None
            break
        total += per_model
    else:
        estimate = round(total, 6)
    return CostPreview(
        task=task,
        model_chain=chain,
        estimate_usd=estimate,
        will_run="",
    )


def describe_will_run(
    action: str,
    *,
    mode: str | None = None,
    extra: dict[str, Any] | None = None,
) -> str:
    """Compose the ``will_run`` line shown on the confirm step."""
    parts: list[str] = [action]
    if mode is not None:
        parts.append(f"({mode})")
    if extra:
        for key, value in extra.items():
            parts.append(f"{key}={value}")
    return " ".join(parts)
