from pathlib import Path

import pytest

from paper_rag.config import AppConfig, missing_provider_secrets
from paper_rag.errors import ConfigError

REPO_ROOT = Path(__file__).resolve().parents[1]

VALID = """
providers:
  anthropic: {type: anthropic-messages, base_url: https://api.anthropic.com}
  local: {type: openai-compatible, base_url: http://localhost:8000/v1, requires_api_key: false}
models:
  anthropic/sonnet:
    provider: anthropic
    retention_class: account-dependent
    tool_calling: true
    sampling_parameters: false
    pricing: {input_usd_per_mtok: 3.0, output_usd_per_mtok: 15.0}
  local/llama:
    provider: local
    retention_class: local-only
tasks:
  ask: {models: [anthropic/sonnet, local/llama]}
  evaluation: {fallback_disabled: true}
collections:
  confidential: {allowed_models: ["local/*"]}
  open: {allowed_retention_classes: [local-only, account-dependent]}
"""


def write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "config.yaml"
    p.write_text(text)
    return p


def test_committed_default_config_is_valid() -> None:
    cfg = AppConfig.load(REPO_ROOT / "config.yaml", env={})
    assert "ask" in cfg.tasks
    assert cfg.tasks["evaluation"].fallback_disabled


def test_valid_config_loads_and_derives_model_names(tmp_path: Path) -> None:
    cfg = AppConfig.load(write(tmp_path, VALID), env={})
    assert cfg.models["anthropic/sonnet"].model_name == "sonnet"  # derived from id
    assert len(cfg.config_hash) == 64


def test_hash_stable_across_key_order(tmp_path: Path) -> None:
    reordered = VALID.replace(
        "anthropic: {type: anthropic-messages, base_url: https://api.anthropic.com}\n"
        "  local: {type: openai-compatible, base_url: http://localhost:8000/v1, "
        "requires_api_key: false}",
        "local: {type: openai-compatible, base_url: http://localhost:8000/v1, "
        "requires_api_key: false}\n"
        "  anthropic: {type: anthropic-messages, base_url: https://api.anthropic.com}",
    )
    a = AppConfig.load(write(tmp_path, VALID), env={})
    b = AppConfig.load(write(tmp_path, reordered), env={})
    assert a.config_hash == b.config_hash


def test_unknown_top_level_key_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="surprise"):
        AppConfig.load(write(tmp_path, VALID + "\nsurprise: 1\n"), env={})


def test_unknown_provider_type_rejected(tmp_path: Path) -> None:
    bad = VALID.replace("type: anthropic-messages", "type: grpc-magic")
    with pytest.raises(ConfigError):
        AppConfig.load(write(tmp_path, bad), env={})


def test_model_referencing_missing_provider(tmp_path: Path) -> None:
    bad = VALID.replace("provider: local\n", "provider: nowhere\n")
    with pytest.raises(ConfigError, match="'nowhere' is not defined in providers"):
        AppConfig.load(write(tmp_path, bad), env={})


def test_task_referencing_missing_model(tmp_path: Path) -> None:
    bad = VALID.replace(
        "models: [anthropic/sonnet, local/llama]", "models: [anthropic/sonnet, ghost/model]"
    )
    with pytest.raises(ConfigError, match="unknown model 'ghost/model'"):
        AppConfig.load(write(tmp_path, bad), env={})


def test_standard_task_without_models_fails(tmp_path: Path) -> None:
    bad = VALID.replace("ask: {models: [anthropic/sonnet, local/llama]}", "ask: {models: []}")
    with pytest.raises(ConfigError, match="has no models"):
        AppConfig.load(write(tmp_path, bad), env={})


def test_evaluation_with_fallback_enabled_fails(tmp_path: Path) -> None:
    bad = VALID.replace(
        "evaluation: {fallback_disabled: true}",
        "evaluation: {fallback_disabled: false, models: [local/llama]}",
    )
    with pytest.raises(ConfigError, match="fallback_disabled"):
        AppConfig.load(write(tmp_path, bad), env={})


def test_collection_with_unknown_explicit_model_fails(tmp_path: Path) -> None:
    bad = VALID.replace('allowed_models: ["local/*"]', 'allowed_models: ["ghost/model"]')
    with pytest.raises(ConfigError, match="unknown model 'ghost/model'"):
        AppConfig.load(write(tmp_path, bad), env={})


def test_invalid_retention_class_fails(tmp_path: Path) -> None:
    bad = VALID.replace("retention_class: local-only", "retention_class: forever")
    with pytest.raises(ConfigError):
        AppConfig.load(write(tmp_path, bad), env={})


def test_secrets_never_in_config_repr(tmp_path: Path) -> None:
    secret = "sk-super-secret-value"
    cfg = AppConfig.load(write(tmp_path, VALID), env={"ANTHROPIC_API_KEY": secret})
    assert secret not in repr(cfg)
    assert secret not in cfg.model_dump_json()
    assert secret not in cfg.config_hash


def test_missing_provider_secrets_respects_requires_api_key(tmp_path: Path) -> None:
    cfg = AppConfig.load(write(tmp_path, VALID), env={})
    # 'local' has requires_api_key: false -> only anthropic's var is reported.
    assert missing_provider_secrets(cfg, {}) == ["ANTHROPIC_API_KEY"]
    assert missing_provider_secrets(cfg, {"ANTHROPIC_API_KEY": "x"}) == []


def test_retrieval_defaults_are_baseline_with_observe_mode_gate(tmp_path: Path) -> None:
    cfg = AppConfig.load(write(tmp_path, VALID), env={})
    assert cfg.retrieval.mode == "baseline"
    assert cfg.retrieval.fusion.k == 60
    assert cfg.retrieval.fusion.signals == ["statement", "technique", "lexical"]
    gate = cfg.retrieval.gate
    # ADR-021 observe mode: records decisions, can never abstain on a non-empty list.
    assert gate.enabled
    assert gate.min_fused_score == 0.0
    assert gate.min_signals == 1


def test_fusion_config_validation(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        AppConfig.load(write(tmp_path, VALID + "\nretrieval:\n  fusion: {k: 0}\n"), env={})
    with pytest.raises(ConfigError):
        AppConfig.load(write(tmp_path, VALID + "\nretrieval:\n  fusion: {signals: []}\n"), env={})
    with pytest.raises(ConfigError, match="duplicates"):
        AppConfig.load(
            write(tmp_path, VALID + "\nretrieval:\n  fusion: {signals: [lexical, lexical]}\n"),
            env={},
        )
    with pytest.raises(ConfigError):
        AppConfig.load(
            write(tmp_path, VALID + "\nretrieval:\n  fusion: {signals: [semantic]}\n"),
            env={},
        )
    with pytest.raises(ConfigError):
        AppConfig.load(
            write(tmp_path, VALID + "\nretrieval:\n  fusion: {k: 60, weights: [1, 2]}\n"),
            env={},
        )


def test_gate_min_signals_cannot_exceed_configured_signals(tmp_path: Path) -> None:
    bad = VALID + (
        "\nretrieval:\n  fusion: {signals: [lexical, statement]}\n  gate: {min_signals: 3}\n"
    )
    with pytest.raises(ConfigError, match="min_signals"):
        AppConfig.load(write(tmp_path, bad), env={})


def test_retrieval_mode_is_baseline_or_fusion(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        AppConfig.load(write(tmp_path, VALID + "\nretrieval:\n  mode: hybrid\n"), env={})
    cfg = AppConfig.load(write(tmp_path, VALID + "\nretrieval:\n  mode: fusion\n"), env={})
    assert cfg.retrieval.mode == "fusion"


def test_socratic_defaults_pin_owner_decisions(tmp_path: Path) -> None:
    cfg = AppConfig.load(write(tmp_path, VALID), env={})

    assert cfg.socratic.levels_max == 4
    assert cfg.socratic.max_level_step == 1
    assert cfg.socratic.guard_violation_policy == "fail_closed"
    assert not cfg.socratic.auto_retry_on_guard_violation
    assert cfg.socratic.max_cost_per_session_usd == 1.0


@pytest.mark.parametrize(
    "socratic_yaml",
    [
        "levels_max: 0",
        "levels_max: 5",
        "max_level_step: 2",
        "guard_violation_policy: warn_only",
        "auto_retry_on_guard_violation: true",
        "max_cost_per_session_usd: 0",
    ],
)
def test_socratic_policy_rejects_unsupported_or_unsafe_values(
    tmp_path: Path,
    socratic_yaml: str,
) -> None:
    with pytest.raises(ConfigError):
        AppConfig.load(write(tmp_path, VALID + f"\nsocratic:\n  {socratic_yaml}\n"), env={})


def test_socratic_cost_cap_can_be_overridden(tmp_path: Path) -> None:
    cfg = AppConfig.load(
        write(tmp_path, VALID + "\nsocratic:\n  max_cost_per_session_usd: 2.5\n"),
        env={},
    )
    assert cfg.socratic.max_cost_per_session_usd == 2.5


def test_formalization_defaults_pin_owner_decisions(tmp_path: Path) -> None:
    cfg = AppConfig.load(write(tmp_path, VALID), env={})

    assert cfg.formalization.lean_toolchain == "leanprover/lean4:v4.25.0"
    assert cfg.formalization.lean_oci_image is None
    assert cfg.formalization.lean_oci_runtime == "docker"
    assert cfg.formalization.elab_timeout_s == 60
    assert cfg.formalization.memory_cap_gb == 4
    assert cfg.formalization.pids_limit == 64
    assert cfg.formalization.output_cap_bytes == 4 * 1024 * 1024
    assert cfg.formalization.scratch_mb == 256
    assert cfg.formalization.network_disabled is True
    assert cfg.formalization.refuse_if_toolchain_absent is True
    assert cfg.formalization.max_cost_per_session_usd == 1.0
    assert cfg.formalization.auto_confirm_interpretation is False


@pytest.mark.parametrize(
    "formalization_yaml",
    [
        "elab_timeout_s: 0",
        "elab_timeout_s: 61",
        "memory_cap_gb: 0",
        "memory_cap_gb: 5",
        "pids_limit: 65",
        "output_cap_bytes: 4194305",
        "scratch_mb: 257",
        "nofile_limit: 257",
        "cpu_limit: 1.1",
        "lean_oci_runtime: podman",
        "lean_oci_image: ghcr.io/example/lean:latest",
        "lean_oci_image: ghcr.io/example/lean@sha256:ABCDEF",
        "network_disabled: false",
        "refuse_if_toolchain_absent: false",
        "max_cost_per_session_usd: 0",
        "auto_confirm_interpretation: true",
    ],
)
def test_formalization_policy_rejects_unsupported_or_unsafe_values(
    tmp_path: Path,
    formalization_yaml: str,
) -> None:
    with pytest.raises(ConfigError):
        AppConfig.load(
            write(tmp_path, VALID + f"\nformalization:\n  {formalization_yaml}\n"), env={}
        )


def test_formalization_cost_cap_can_be_overridden(tmp_path: Path) -> None:
    cfg = AppConfig.load(
        write(tmp_path, VALID + "\nformalization:\n  max_cost_per_session_usd: 2.5\n"),
        env={},
    )
    assert cfg.formalization.max_cost_per_session_usd == 2.5


def test_committed_default_config_relaxes_formalization_tool_execution() -> None:
    cfg = AppConfig.load(REPO_ROOT / "config.yaml", env={})
    assert cfg.tasks["formalization"].require_tool_execution is False
