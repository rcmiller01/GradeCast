from __future__ import annotations

from pathlib import Path

import pytest

from app.core import judge_policy
from app.harness.crop_service import CropService
from app.harness.lanes import FamilyLaneRuntime


REPO_ROOT = Path(__file__).resolve().parents[2]
POLICY_FILE = REPO_ROOT / "config" / "judge_policy.yaml"


@pytest.fixture(autouse=True)
def clear_policy(monkeypatch):
    names = [
        "JUDGE_POLICY_FILE",
        "PREMIUM_VLM_JUDGE_CONF_THRESHOLDS",
        "PREMIUM_VLM_JUDGE_MIN_CONFIDENCE",
        "VLM_DESCRIBE_MODEL",
        "GEMMA_DESCRIBE_MODEL",
        "VLM_DESCRIBE_CLASSES",
        "GEMMA_DESCRIBE_CLASSES",
        "PREMIUM_QWEN_CODEX_PRIMARY_MODEL_ROUTER_ENABLED",
        "PREMIUM_QWEN_CODEX_PRIMARY_MODEL_BY_CLASS",
        "PREMIUM_ENABLE_JUDGE_CRITIC",
        "PREMIUM_JUDGE_CRITIC_MODE",
        "PREMIUM_QWEN_CODEX_SINGLE_PRIMARY_PASS",
        "PREMIUM_QWEN_CODEX_EDGE_CONSENSUS_REVIEW_RESCUE",
        "PREMIUM_QWEN_CODEX_SECOND_PASS_PROVIDER",
        "PREMIUM_QWEN_CODEX_KIMI_SECOND_PASS_POLICY",
        "PREMIUM_QWEN_CODEX_SECOND_PASS_MODEL",
        "PREMIUM_QWEN_CODEX_SECOND_PASS_BACKEND",
        "PREMIUM_QWEN_CODEX_KIMI_DISAGREEMENT_CRITIC_ENABLED",
        "PREMIUM_QWEN_CODEX_KIMI_DISAGREEMENT_MODEL",
        "PREMIUM_QWEN_CODEX_KIMI_DISAGREEMENT_BACKEND",
        "PREMIUM_QWEN_CODEX_KIMI_CONFIRM_MODE",
    ]
    for name in names:
        monkeypatch.delenv(name, raising=False)
    judge_policy.clear_policy_cache()
    yield
    judge_policy.clear_policy_cache()


def test_judge_policy_unset_keeps_existing_runtime_defaults(monkeypatch):
    monkeypatch.setattr("app.harness.lanes.app_settings.PREMIUM_VLM_PROVIDER", "openrouter")
    runtime = FamilyLaneRuntime(CropService())

    assert runtime._judge_confidence_thresholds == {}
    assert runtime._judge_confidence_fallback == 0.0
    assert runtime._qwen_codex_primary_model_router_enabled is False
    assert runtime._qwen_codex_primary_model_by_class == {}
    assert runtime._judge_critic_mode == "observe"
    assert runtime._qwen_codex_second_pass_provider == "qwen"
    assert runtime._qwen_codex_kimi_disagreement_critic_enabled is False
    assert runtime._qwen_codex_edge_consensus_review_rescue_enabled is False


def test_judge_policy_shipped_file_matches_locked_policy_defaults(monkeypatch):
    monkeypatch.setenv("JUDGE_POLICY_FILE", str(POLICY_FILE))
    monkeypatch.setattr("app.harness.lanes.app_settings.PREMIUM_VLM_PROVIDER", "openrouter")

    runtime = FamilyLaneRuntime(CropService())

    assert judge_policy.policy_version() == "judge_policy.v2"
    assert runtime._judge_confidence_thresholds == {
        "corner_wear": 0.80,
        "stain": 0.16,
        "staple_issue": 0.65,
        "surface_wear": 0.25,
        "water_damage": 0.80,
        "writing_marking": 0.60,
    }
    assert runtime._judge_confidence_fallback == 0.0
    assert runtime._describe_agent.__dict__["_model"] == "qwen/qwen3-vl-235b-a22b-instruct"
    assert "spine_issue" in runtime._describe_classes()
    assert runtime._qwen_codex_primary_model_router_enabled is True
    assert runtime._qwen_codex_primary_model_by_class == {"spine_issue": "x-ai/grok-4.3"}
    assert runtime._judge_critic_mode == "observe"
    assert runtime._qwen_codex_single_primary_pass is True
    assert runtime._qwen_codex_second_pass_provider == "kimi"
    assert runtime._qwen_codex_kimi_second_pass_policy == "rare_defect_verifier"
    assert runtime._qwen_codex_second_pass_model == "anthropic/claude-sonnet-5"
    assert runtime._qwen_codex_second_pass_backend == "openrouter"
    assert runtime._qwen_codex_kimi_disagreement_critic_enabled is True
    assert runtime._qwen_codex_kimi_disagreement_model == "anthropic/claude-sonnet-5"
    assert runtime._qwen_codex_kimi_disagreement_backend == "openrouter"
    assert runtime._qwen_codex_kimi_confirm_mode == "review"
    assert runtime._qwen_codex_edge_consensus_review_rescue_enabled is True


def test_judge_policy_env_overrides_policy(monkeypatch):
    monkeypatch.setenv("JUDGE_POLICY_FILE", str(POLICY_FILE))
    monkeypatch.setenv("PREMIUM_VLM_JUDGE_CONF_THRESHOLDS", "water_damage=0.42")
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_PRIMARY_MODEL_ROUTER_ENABLED", "false")
    monkeypatch.setenv("VLM_DESCRIBE_CLASSES", "corner_wear")
    monkeypatch.setenv("PREMIUM_JUDGE_CRITIC_MODE", "active")

    runtime = FamilyLaneRuntime(CropService())

    assert runtime._judge_confidence_thresholds == {"water_damage": 0.42}
    assert runtime._qwen_codex_primary_model_router_enabled is False
    assert runtime._describe_classes() == {"corner_wear"}
    assert runtime._judge_critic_mode == "active"
