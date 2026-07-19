"""ModelPolicyEngine (spec §9): pure decision component evaluated BEFORE routing.

Order (spec §4.3): collection policy -> allowed model -> required capabilities ->
routing -> fallback. Never pick a model first and check permissions later.
"""

import logging
from fnmatch import fnmatch

from pydantic import BaseModel, ConfigDict

from paper_rag.config import AppConfig, CollectionConfig, ModelConfig, RetentionClass, TaskConfig

logger = logging.getLogger(__name__)


class CollectionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed_models: list[str] | None = None  # explicit ids or fnmatch patterns
    allowed_retention_classes: list[RetentionClass] | None = None
    require_zdr: bool = False

    @classmethod
    def from_config(cls, cfg: CollectionConfig) -> "CollectionPolicy":
        return cls(
            allowed_models=cfg.allowed_models,
            allowed_retention_classes=cfg.allowed_retention_classes,
            require_zdr=cfg.require_zdr,
        )


class TaskRequirements(BaseModel):
    model_config = ConfigDict(extra="forbid")

    require_tool_calling: bool = False
    require_structured_output: bool = False
    require_tool_execution: bool = False
    min_context_window: int | None = None

    @classmethod
    def from_config(cls, cfg: TaskConfig) -> "TaskRequirements":
        return cls(
            require_tool_calling=cfg.require_tool_calling,
            require_structured_output=cfg.require_structured_output,
            require_tool_execution=cfg.require_tool_execution,
        )


class PolicyDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed: bool
    reasons: list[str]


class ModelPolicyEngine:
    def __init__(self, config: AppConfig):
        self._config = config

    def evaluate(
        self,
        *,
        model_id: str,
        collection: str | None = None,
        task: str | None = None,
    ) -> PolicyDecision:
        """Convenience wrapper resolving names from config."""
        coll_policy = None
        if collection is not None:
            ccfg = self._config.collections.get(collection)
            if ccfg is None:
                return PolicyDecision(allowed=False, reasons=[f"unknown collection '{collection}'"])
            coll_policy = CollectionPolicy.from_config(ccfg)
        task_reqs = None
        if task is not None and task in self._config.tasks:
            task_reqs = TaskRequirements.from_config(self._config.tasks[task])
        model_cfg = self._config.models.get(model_id)
        if model_cfg is None:
            return PolicyDecision(allowed=False, reasons=[f"unknown model '{model_id}'"])
        return self.evaluate_candidate(
            collection_policy=coll_policy,
            task_requirements=task_reqs,
            model_id=model_id,
            model=model_cfg,
        )

    @staticmethod
    def evaluate_candidate(
        *,
        collection_policy: CollectionPolicy | None,
        task_requirements: TaskRequirements | None,
        model_id: str,
        model: ModelConfig,
    ) -> PolicyDecision:
        reasons: list[str] = []

        # 1) Collection policy first (spec §4.3).
        if collection_policy is not None:
            if collection_policy.allowed_models is not None and not any(
                pattern == model_id or fnmatch(model_id, pattern)
                for pattern in collection_policy.allowed_models
            ):
                reasons.append(
                    f"model '{model_id}' not in collection allowed_models "
                    f"{collection_policy.allowed_models}"
                )
            if (
                collection_policy.allowed_retention_classes is not None
                and model.retention_class not in collection_policy.allowed_retention_classes
            ):
                reasons.append(
                    f"retention class '{model.retention_class}' not in allowed "
                    f"{collection_policy.allowed_retention_classes}"
                )
            if collection_policy.require_zdr and model.supports_zdr is not True:
                reasons.append(
                    f"collection requires ZDR but model supports_zdr={model.supports_zdr!r}"
                )

        # 2) Required capabilities.
        if task_requirements is not None:
            if task_requirements.require_tool_calling and not model.tool_calling:
                reasons.append("task requires tool calling; model does not support it")
            if task_requirements.require_structured_output and not model.structured_output:
                reasons.append("task requires structured output; model does not support it")
            if task_requirements.require_tool_execution and not model.tool_execution:
                reasons.append("task requires tool execution; model does not support it")
            if (
                task_requirements.min_context_window is not None
                and model.context_window is not None
                and model.context_window < task_requirements.min_context_window
            ):
                reasons.append(
                    f"context window {model.context_window} < required "
                    f"{task_requirements.min_context_window}"
                )

        decision = PolicyDecision(allowed=not reasons, reasons=reasons or ["allowed"])
        logger.info(
            "policy decision model=%s allowed=%s reasons=%s",
            model_id,
            decision.allowed,
            decision.reasons,
        )
        return decision
