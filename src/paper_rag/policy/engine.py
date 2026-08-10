"""Routing and budget policy applied before every model call."""

from __future__ import annotations

import logging
from fnmatch import fnmatch

from pydantic import BaseModel, ConfigDict

from paper_rag.collection_scope import CollectionScope
from paper_rag.config import AppConfig
from paper_rag.domain.errors import BudgetExceededError, PolicyViolationError
from paper_rag.domain.policies import ModelPolicyEngine
from paper_rag.errors import PolicyError
from paper_rag.providers import GenerationRequest, GenerationResult, ProviderRegistry

logger = logging.getLogger(__name__)


class Budget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_cost_per_request_usd: float | None = None
    max_cost_per_job_usd: float | None = None


class RoutingDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chain: list[str]
    params_by_model: dict[str, dict]
    budget: Budget
    fallback_allowed: bool
    reason: str


class PolicyEngine:
    def __init__(self, config: AppConfig):
        self.config = config
        self._models = ModelPolicyEngine(config)

    def decide(
        self,
        task: str,
        collection: str | None = None,
        *,
        requested_model_id: str | None = None,
        collection_scope: CollectionScope | None = None,
    ) -> RoutingDecision:
        task_config = self.config.tasks.get(task)
        if task_config is None:
            raise PolicyError(f"unknown task '{task}'")
        candidates = [requested_model_id] if requested_model_id else list(task_config.models)
        if not candidates:
            raise PolicyError(
                f"task '{task}' has no configured models; provide an explicit model for this run"
            )
        if collection_scope is not None:
            if collection != collection_scope.collection_name:
                raise PolicyViolationError("routing collection does not match resolved scope")
            if not collection_scope.allowed_paper_ids:
                raise PolicyViolationError("resolved collection scope contains no papers")

        # Every candidate is checked against collection policy and capabilities before
        # routing chooses the first allowed model (spec §4.3/§9).
        allowed: list[str] = []
        rejected: list[str] = []
        for model_id in candidates:
            configured_collection = collection
            if collection_scope is not None and collection not in self.config.collections:
                configured_collection = None
            decision = self._models.evaluate(
                model_id=model_id,
                collection=configured_collection,
                task=task,
            )
            if decision.allowed:
                model = self.config.models[model_id]
                scope_reasons: list[str] = []
                if collection_scope is not None:
                    if collection_scope.allowed_models is not None and not any(
                        pattern == model_id or fnmatch(model_id, pattern)
                        for pattern in collection_scope.allowed_models
                    ):
                        scope_reasons.append("model denied by resolved collection policy")
                    if (
                        collection_scope.allowed_retention_classes is not None
                        and model.retention_class not in collection_scope.allowed_retention_classes
                    ):
                        scope_reasons.append("retention class denied by resolved collection policy")
                if scope_reasons:
                    rejected.append(f"{model_id}: {', '.join(scope_reasons)}")
                else:
                    allowed.append(model_id)
            else:
                rejected.append(f"{model_id}: {', '.join(decision.reasons)}")
        if not allowed:
            detail = "; ".join(rejected) or "no candidates"
            raise PolicyViolationError(f"no model allowed for task '{task}': {detail}")

        is_evaluation = task == "evaluation" or task.startswith("eval")
        # Spec §8.3 defers production fallback to T1b. PR-0 therefore resolves one
        # permitted model per call. Keeping the decision field makes the invariant
        # explicit and lets later work add fallback without moving policy checks.
        selected = [allowed[0]]
        reason = f"selected {selected[0]} after policy filtering"
        if rejected:
            reason += f"; rejected {len(rejected)} candidate(s)"
        if is_evaluation:
            reason += "; evaluation fallback disabled"
        else:
            reason += "; automatic fallback deferred to T1b"
        routing = RoutingDecision(
            chain=selected,
            params_by_model={
                model_id: dict(self.config.models[model_id].params) for model_id in selected
            },
            budget=Budget(
                max_cost_per_request_usd=task_config.max_cost_per_request_usd,
                max_cost_per_job_usd=task_config.max_cost_per_job_usd,
            ),
            fallback_allowed=False,
            reason=reason,
        )
        logger.info(
            "routing decision task=%s collection=%s chain=%s fallback=%s reason=%s",
            task,
            collection,
            routing.chain,
            routing.fallback_allowed,
            routing.reason,
        )
        return routing

    def assert_within_budget(
        self,
        model_id: str,
        request: GenerationRequest,
        budget: Budget,
    ) -> None:
        """Conservative pre-call estimate when a pricing snapshot is available."""
        estimate = self.estimate_request_cost(model_id, request)
        if estimate is None:
            return
        limits = [
            limit
            for limit in (budget.max_cost_per_request_usd, budget.max_cost_per_job_usd)
            if limit is not None
        ]
        if limits and estimate > min(limits):
            raise BudgetExceededError(
                f"estimated request cost ${estimate:.6f} exceeds budget ${min(limits):.6f} "
                f"for model '{model_id}'"
            )

    def estimate_request_cost(
        self,
        model_id: str,
        request: GenerationRequest,
    ) -> float | None:
        """Conservative request estimate, or None when pricing is undeclared."""

        pricing = self.config.models[model_id].pricing
        if pricing is None:
            return None
        model = self.config.models[model_id]
        max_tokens = request.max_tokens or model.max_tokens_default
        prompt_chars = len(request.system) + sum(
            len(message.content) for message in request.messages
        )
        estimated_input_tokens = max(1, (prompt_chars + 3) // 4)
        return (
            estimated_input_tokens * pricing.input_usd_per_mtok
            + max_tokens * pricing.output_usd_per_mtok
        ) / 1_000_000


def generate_with_policy(
    engine: PolicyEngine,
    providers: ProviderRegistry,
    task: str,
    request: GenerationRequest,
    collection: str | None = None,
    *,
    requested_model_id: str | None = None,
    collection_scope: CollectionScope | None = None,
) -> GenerationResult:
    """Authorize and execute exactly one model call through the shared registry."""
    decision = engine.decide(
        task,
        collection,
        requested_model_id=requested_model_id,
        collection_scope=collection_scope,
    )
    model_id = decision.chain[0]
    engine.assert_within_budget(model_id, request, decision.budget)
    return providers.generate(model_id, request, fallback_used=False)
