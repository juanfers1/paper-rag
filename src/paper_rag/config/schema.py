"""Config schema (spec §7, ADR-004). Non-secret, fully validated at startup.

Secrets never enter these models: they are read from the environment at the point of
client construction only, so no repr/log/hash of the config can leak them.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, model_validator

from paper_rag.config.hashing import stable_hash
from paper_rag.errors import ConfigError

RetentionClass = Literal["local-only", "zero-retention", "account-dependent", "required-30-days"]

# Parameters that count as sampling parameters (spec §7.2: unsupported parameters are
# rejected before any call; see providers/registry.py).
SAMPLING_PARAMETERS = {"temperature", "top_p", "top_k"}


class ProviderExecutionConfig(BaseModel):
    """S08's one bounded execution policy for a provider transport."""

    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=3, ge=1, le=10)
    overall_timeout_s: float = Field(default=60.0, gt=0, le=600)
    connect_timeout_s: float = Field(default=5.0, gt=0, le=300)
    read_timeout_s: float = Field(default=30.0, gt=0, le=600)
    write_timeout_s: float = Field(default=10.0, gt=0, le=300)
    pool_timeout_s: float = Field(default=5.0, gt=0, le=300)
    max_concurrency_per_task: int = Field(default=4, ge=1, le=128)
    concurrency_acquire_timeout_s: float = Field(default=0.0, ge=0, le=60)


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["anthropic-messages", "openai-compatible"]
    base_url: str | None = None
    # Env var holding this provider's API key; defaults to <PROVIDER>_API_KEY.
    api_key_env: str | None = None
    requires_api_key: bool = True  # local endpoints may not need one
    execution: ProviderExecutionConfig = ProviderExecutionConfig()


class PricingSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_usd_per_mtok: float = Field(ge=0)
    output_usd_per_mtok: float = Field(ge=0)


class ModelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    provider: str
    # Provider-side model name; defaults to the part after the first '/' of the id.
    model_name: str | None = None
    tool_calling: bool = False
    tool_execution: bool = False
    structured_output: bool = False
    sampling_parameters: bool = True
    retention_class: RetentionClass
    supports_zdr: bool | Literal["account-dependent"] = False
    context_window: int | None = Field(default=None, gt=0)
    max_tokens_default: int = Field(default=1024, ge=1)
    params: dict[str, Any] = Field(default_factory=dict)
    # spec §8.4: never invent prices; None means "cost unknown" -> stored as null.
    pricing: PricingSnapshot | None = None


class TaskConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    models: list[str] = Field(default_factory=list)  # ordered chain; first is primary
    fallback_disabled: bool = False
    max_cost_per_request_usd: float | None = Field(default=None, gt=0)
    max_cost_per_job_usd: float | None = Field(default=None, gt=0)
    on_exhaustion: Literal["fail", "pause"] = "fail"
    require_tool_calling: bool = False
    require_structured_output: bool = False
    require_tool_execution: bool = False


class CollectionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visibility: Literal["private", "project", "public"] = "private"
    # Explicit ids or fnmatch patterns like "local/*". None = no model restriction.
    allowed_models: list[str] | None = None
    allowed_retention_classes: list[RetentionClass] | None = None
    require_zdr: bool = False


class ChunkingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size: int = Field(default=1000, gt=0)
    overlap: int = Field(default=200, ge=0)

    @model_validator(mode="after")
    def _overlap_smaller_than_size(self) -> "ChunkingConfig":
        if self.overlap >= self.size:
            raise ValueError(f"chunking.overlap ({self.overlap}) must be < size ({self.size})")
        return self


RetrievalSignalName = Literal["statement", "technique", "lexical"]


def _default_signals() -> list[RetrievalSignalName]:
    return ["statement", "technique", "lexical"]


class FusionConfig(BaseModel):
    """RRF fusion settings (ADR-019). ``k`` is the standard RRF constant."""

    model_config = ConfigDict(extra="forbid")

    k: int = Field(default=60, gt=0)
    signals: list[RetrievalSignalName] = Field(
        default_factory=_default_signals,
        min_length=1,
    )

    @model_validator(mode="after")
    def _unique_signals(self) -> "FusionConfig":
        if len(set(self.signals)) != len(self.signals):
            raise ValueError("retrieval.fusion.signals must not contain duplicates")
        return self


class GateConfig(BaseModel):
    """Experimental relevance/abstention gate settings (ADR-021).

    Defaults are observe mode: thresholds that never abstain a non-empty fused
    result, so score/support decisions are recorded without changing behavior
    until the owner calibrates them from a dev-split sweep. No candidates still
    abstains because there is no grounding to send to a provider.
    """

    model_config = ConfigDict(extra="forbid")

    min_fused_score: float = Field(default=0.0, ge=0)
    min_signals: int = Field(default=1, ge=1)
    enabled: bool = True


class RetrievalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    top_k: int = Field(default=5, gt=0)
    embedder: str = "bge-small-en-v1.5"
    mode: Literal["baseline", "fusion"] = "baseline"
    fusion: FusionConfig = FusionConfig()
    gate: GateConfig = GateConfig()
    context_max_bytes: int = Field(default=32_768, gt=0)
    context_max_tokens: int = Field(default=8_192, gt=0)

    @model_validator(mode="after")
    def _gate_thresholds_reachable(self) -> "RetrievalConfig":
        if self.gate.min_signals > len(self.fusion.signals):
            raise ValueError(
                f"retrieval.gate.min_signals ({self.gate.min_signals}) exceeds the "
                f"number of configured fusion signals ({len(self.fusion.signals)})"
            )
        return self


class SocraticConfig(BaseModel):
    """Owner-selected PR-3 tutoring policy defaults.

    PR-3 implements one escalation and guard policy. Unsupported alternatives are
    rejected rather than accepted and silently ignored.
    """

    model_config = ConfigDict(extra="forbid")

    levels_max: int = Field(default=4, ge=1, le=4)
    max_level_step: Literal[1] = 1
    guard_violation_policy: Literal["fail_closed"] = "fail_closed"
    auto_retry_on_guard_violation: Literal[False] = False
    max_cost_per_session_usd: float = Field(default=1.0, gt=0)


class FormalizationConfig(BaseModel):
    """Owner-selected PR-4 statement-formalization sandbox defaults (ADR-030..035).

    PR-4 implements one sandbox policy. Unsupported alternatives are rejected rather than
    accepted and silently ignored — mirrors SocraticConfig's posture.
    """

    model_config = ConfigDict(extra="forbid")

    lean_toolchain: str = "leanprover/lean4:v4.25.0"
    # S06/ADR-053: the operator-built image contains the pinned Lake dependency closure and
    # trusted compile/audit entrypoints. It must be pulled/provisioned out of band; execution
    # never accepts a mutable tag or performs an implicit network pull.
    lean_oci_image: str | None = Field(
        default=None,
        pattern=r"^[^\s@]+@sha256:[0-9a-f]{64}$",
    )
    lean_oci_runtime: Literal["docker"] = "docker"
    # Owner-provisioned Lake project (pinned lean-toolchain + built Mathlib). PR-4 never
    # installs it (ADR-030); the sandbox refuses to run when it is absent. None until the
    # owner supplies a path (e.g. in config.yaml or via the F5 CLI).
    lean_project_dir: Path | None = None
    elab_timeout_s: int = Field(default=60, gt=0, le=60)
    memory_cap_gb: int = Field(default=4, gt=0, le=4)
    pids_limit: int = Field(default=64, gt=0, le=64)
    output_cap_bytes: int = Field(default=4 * 1024 * 1024, gt=0, le=4 * 1024 * 1024)
    scratch_mb: int = Field(default=256, gt=0, le=256)
    nofile_limit: int = Field(default=256, gt=0, le=256)
    cpu_limit: float = Field(default=1.0, gt=0, le=1.0)
    network_disabled: Literal[True] = True
    refuse_if_toolchain_absent: Literal[True] = True
    max_cost_per_session_usd: float = Field(default=1.0, gt=0)
    auto_confirm_interpretation: Literal[False] = False


class PathsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    db: Path = Path("data/paper_rag.sqlite3")
    chroma: Path = Path("data/chroma_db")
    raw_pdfs: Path = Path("data/raw_pdfs")
    golden: Path = Path("data/golden")
    reports: Path = Path("reports")


PathName = Literal["db", "chroma", "raw_pdfs", "golden", "reports"]


class GuiConfig(BaseModel):
    """Thin web GUI settings (PR-5 ADR-036). Loopback-only, single-user, no auth.

    The GUI is a pure adapter over the existing engines; these fields only control
    the bind address, surface toggles, and CSRF posture. LAN/remote binding is
    out of scope and rejected by the CLI command.
    """

    model_config = ConfigDict(extra="forbid")

    host: str = "127.0.0.1"  # loopback only; LAN bind is out of scope (ADR-036)
    port: int = Field(default=8787, gt=0, lt=65536)
    enable_socratic: bool = True
    enable_formalize: bool = True
    csrf_required: bool = True


class CapabilitiesConfig(BaseModel):
    """S01 emergency containment gates (forensic remediation roadmap, card S01).

    Three dangerous capabilities are pinned to ``Literal[False]`` so an "enabled"
    value is **un-validatable in production YAML** — exactly the pattern used by
    ``FormalizationConfig.network_disabled`` / ``refuse_if_toolchain_absent`` and
    required by the merged S01 plan. Production cannot lift a gate; tests bypass
    the gate via dependency injection (a containment wrapper around a recording
    fake, ``FakeLeanCompiler`` injection), never via production config.

    Re-enable exit chains (no intermediate card may silently lift a gate):
    - ``remote_rag_generation``: S03 + S04 + S07 + S08 + S09B + S10
    - ``real_lean_execution``:   S02B + S05 + S06 + S07
    - ``untrusted_pdf_ingestion``: S11 + S12A + S12B
    """

    model_config = ConfigDict(extra="forbid")

    remote_rag_generation: Literal[False] = False
    real_lean_execution: Literal[False] = False
    untrusted_pdf_ingestion: Literal[False] = False


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # S02B: the directory the config file was loaded from. Private attribute, so
    # it is excluded from ``model_dump`` and therefore from ``config_hash`` —
    # hashes must not vary with the machine or checkout location.
    _config_root: Path | None = PrivateAttr(default=None)

    providers: dict[str, ProviderConfig]
    models: dict[str, ModelConfig]
    tasks: dict[str, TaskConfig]
    collections: dict[str, CollectionConfig] = Field(default_factory=dict)
    chunking: ChunkingConfig = ChunkingConfig()
    retrieval: RetrievalConfig = RetrievalConfig()
    socratic: SocraticConfig = SocraticConfig()
    formalization: FormalizationConfig = FormalizationConfig()
    gui: GuiConfig = GuiConfig()
    capabilities: CapabilitiesConfig = CapabilitiesConfig()
    paths: PathsConfig = PathsConfig()

    @model_validator(mode="after")
    def _cross_references(self) -> "AppConfig":
        problems: list[str] = []
        for model_id, m in self.models.items():
            if m.provider not in self.providers:
                problems.append(
                    f"models.{model_id}.provider '{m.provider}' is not defined in providers "
                    f"(known: {sorted(self.providers)})"
                )
            if m.model_name is None:
                # "anthropic/claude-sonnet-5" -> provider-side name "claude-sonnet-5"
                m.model_name = model_id.split("/", 1)[1] if "/" in model_id else model_id
        for task_name, t in self.tasks.items():
            for model_id in t.models:
                if model_id not in self.models:
                    problems.append(
                        f"tasks.{task_name} references unknown model '{model_id}' "
                        f"(known: {sorted(self.models)})"
                    )
            if not t.models and not t.fallback_disabled:
                problems.append(
                    f"tasks.{task_name} has no models; only settings-only tasks with "
                    "fallback_disabled: true may omit them (spec §7.1 'evaluation')"
                )
            if (task_name == "evaluation" or task_name.startswith("eval")) and (
                not t.fallback_disabled
            ):
                problems.append(
                    f"tasks.{task_name}: evaluation tasks must set fallback_disabled: true "
                    "(spec §4.2)"
                )
        for coll_name, c in self.collections.items():
            for pattern in c.allowed_models or []:
                if "*" not in pattern and "?" not in pattern and pattern not in self.models:
                    problems.append(
                        f"collections.{coll_name} allows unknown model '{pattern}' "
                        f"(known: {sorted(self.models)})"
                    )
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @property
    def config_root(self) -> Path | None:
        """Directory application-owned relative paths anchor to (S02B)."""
        return self._config_root

    def set_config_root(self, root: Path) -> None:
        """Anchor relative ``paths`` entries; used by loaders/tests, set once."""
        self._config_root = root.expanduser().resolve()

    def path_is_external(self, name: PathName) -> bool:
        """Whether ``paths.<name>`` was absolute in YAML and is operator-owned."""
        return getattr(self.paths, name).is_absolute()

    def _resolve_app_owned_path(self, configured: Path, *, field: str) -> Path:
        """Resolve one relative app-owned path and refuse root escapes.

        Absolute YAML values are handled by their callers as operator-owned
        external paths. Relative values are application-owned and therefore may
        not use ``..`` or an existing symlink ancestor to leave ``config_root``.
        """
        root = self._config_root
        if root is None:
            raise ConfigError(
                f"{field} is relative but no config root is set; load the config "
                "with AppConfig.load(path, env) or call set_config_root()"
            )
        resolved = (root / configured).resolve(strict=False)
        if not resolved.is_relative_to(root):
            raise ConfigError(
                f"{field} escapes config root {root}; use a contained relative path "
                "or an explicit absolute path for operator-owned external storage"
            )
        return resolved

    @property
    def resolved_paths(self) -> PathsConfig:
        """``paths`` with every relative entry joined to :meth:`config_root`.

        The stored model keeps paths exactly as written (stable ``config_hash``);
        consumers must use this property, never ``config.paths`` directly, so
        resolution can never depend on the process working directory.
        """
        updates = {
            name: self._resolve_app_owned_path(value, field=f"paths.{name}")
            for name, value in (
                (name, getattr(self.paths, name)) for name in PathsConfig.model_fields
            )
            if not value.is_absolute()
        }
        return self.paths.model_copy(update=updates)

    @property
    def resolved_lean_project_dir(self) -> Path | None:
        """``formalization.lean_project_dir`` anchored like :meth:`resolved_paths`.

        ``None`` and absolute values pass through untouched (absolute paths are
        owner-supplied external projects and need no root); only a relative
        value requires a config root.
        """
        configured = self.formalization.lean_project_dir
        if configured is None or configured.is_absolute():
            return configured
        return self._resolve_app_owned_path(
            configured,
            field="formalization.lean_project_dir",
        )

    @property
    def config_hash(self) -> str:
        """sha256 over the canonical JSON dump of the validated non-secret config."""
        return stable_hash(self.model_dump(mode="json"))

    def api_key_env_for(self, provider_name: str) -> str:
        p = self.providers[provider_name]
        if p.api_key_env:
            return p.api_key_env
        return provider_name.upper().replace("-", "_") + "_API_KEY"

    @classmethod
    def load(cls, path: Path, env: Mapping[str, str]) -> "AppConfig":
        # ``env`` is deliberately accepted by the public interface but never merged
        # into the non-secret model. Secrets are consumed only when clients are built.
        del env
        if not path.exists():
            raise ConfigError(f"config file not found: {path}")
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ConfigError(f"config file {path} is not valid YAML: {exc}") from exc
        if not isinstance(raw, dict):
            raise ConfigError(f"config file {path} must contain a YAML mapping at top level")
        try:
            config = cls.model_validate(raw)
        except ValidationError as exc:
            raise ConfigError(f"invalid config {path}: {exc}") from exc
        config.set_config_root(path.expanduser().resolve().parent)
        return config


def missing_provider_secrets(config: AppConfig, env: Mapping[str, str]) -> list[str]:
    """Names of required api-key env vars that are unset/empty (spec §7.2)."""
    missing: list[str] = []
    for name, p in config.providers.items():
        if not p.requires_api_key:
            continue
        var = config.api_key_env_for(name)
        if not env.get(var, "").strip():
            missing.append(var)
    return missing
