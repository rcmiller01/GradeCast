"""
Application configuration settings.
"""

import os
from pathlib import Path
from typing import Optional

from pydantic_settings import BaseSettings

# Resolve project root: config.py → core → app → impressable-node → comic_grader
_APP_ROOT = Path(__file__).resolve().parents[2]    # impressable-node/
_PROJECT_ROOT = _APP_ROOT.parent                    # comic_grader/
DEFAULT_DESCRIBE_CLASSES = (
    "spine_stress,corner_wear,crease_bend,tear_chip,stain,foxing,"
    "surface_wear,writing_marking,tape,spine_issue,staple_detached,"
    "detached_cover,missing_piece,water_damage,color_fading,staple_issue"
)


def _env_bool(name: str, default: bool = False) -> bool:
    """Parse common truthy env var values."""
    fallback = "true" if default else "false"
    return os.getenv(name, fallback).lower() in {"1", "true", "yes", "on"}


def _find_yolo_model() -> str:
    """Locate the best available YOLO model, preferring trained over pretrained."""
    candidates = [
        # v6 YOLOv26m production checkpoints (current premium/bulk pipeline)
        _PROJECT_ROOT / "models" / "yolov26m_v6_best.pt",
        _PROJECT_ROOT / "weights" / "main" / "yolov26m_v6_best.pt",
        _APP_ROOT / "artifacts" / "v6_yolov26m_best.pt",
        _APP_ROOT / "models" / "yolov26m_v6_best.pt",
        _APP_ROOT / "models" / "yolo" / "best.pt",
        # v5 YOLOv26m trained on 3K VLM dataset (Feb 21 2026)
        _PROJECT_ROOT / "runs" / "detect" / "runs" / "v5_yolov26m" / "yolov26m" / "runs" / "train_20260221_095847" / "weights" / "best.pt",
        # Earlier 200-epoch YOLOv26m
        _PROJECT_ROOT / "training_results" / "vlm_yolov26m_200ep" / "yolov26m" / "runs" / "train_20260210_202819" / "weights" / "best.pt",
        _APP_ROOT / "training_results" / "vlm_yolov26m_200ep" / "yolov26m" / "runs" / "train_20260210_202819" / "weights" / "best.pt",
        # Earlier 200-epoch YOLOv26s
        _PROJECT_ROOT / "training_results" / "vlm_yolov26s_200ep" / "yolov26s" / "runs" / "train_20260210_193346" / "weights" / "best.pt",
        _APP_ROOT / "training_results" / "vlm_yolov26s_200ep" / "yolov26s" / "runs" / "train_20260210_193346" / "weights" / "best.pt",
        # Pretrained fallback (COCO classes)
        _APP_ROOT / "yolo26s.pt",
    ]
    for p in candidates:
        if p.exists():
            return str(p)
    return str(_APP_ROOT / "yolo26s.pt")  # Will warn at runtime if missing


def _find_m2f_model() -> str:
    """Locate the best available Mask2Former model directory."""
    candidates = [
        _PROJECT_ROOT / "models" / "mask2former_v6_best",
        _PROJECT_ROOT / "models" / "mask2former_comic" / "best",
        _APP_ROOT / "models" / "mask2former_v6_best",
        _APP_ROOT / "models" / "mask2former" / "best",
    ]
    for p in candidates:
        if (p / "model.safetensors").exists() or (p / "pytorch_model.bin").exists():
            return str(p)
    return str(_PROJECT_ROOT / "models" / "mask2former_v6_best")


def _find_roi_classifier() -> str:
    """Locate the best available ROI crop classifier checkpoint."""
    candidates = [
        _PROJECT_ROOT / "models" / "roi_classifier" / "best_roi_classifier.pt",
        _PROJECT_ROOT / "models" / "roi_classifier_v1" / "best_roi_classifier.pt",
    ]
    for p in candidates:
        if p.exists():
            return str(p)
    return str(_PROJECT_ROOT / "models" / "roi_classifier" / "best_roi_classifier.pt")


def _find_specialist_model(class_name: str) -> Optional[str]:
    """Locate a per-class specialist YOLO model if available.

    Convention: impressable-node/models/specialists/{class_name}_v{N}_best.pt
    If multiple versions exist, the lexicographically last one (highest N) wins.

    DEPRECATED (Phase 0.5.2): replaced by the model registry at
    `data/model_registry.json`. This function is preserved as a fallback for
    the env-var bootstrap path (`CORNER_WEAR_SPECIALIST_PATH=…`) and for the
    case where the registry has no production entry for the class. New code
    should consult `app.core.model_registry.Registry.get_production(...)`.

    The function silently returns `None` when the directory is absent (the
    common case on dev machines without the production deploy artifacts);
    the deprecation warning fires only when it would have returned a path,
    so dev-machine startup stays quiet.
    """
    specialist_dir = _APP_ROOT / "models" / "specialists"
    if not specialist_dir.exists():
        return None
    matches = sorted(specialist_dir.glob(f"{class_name}_v*_best.pt"))
    if not matches:
        return None
    import warnings as _w
    _w.warn(
        f"_find_specialist_model('{class_name}') auto-discovery is deprecated; "
        "register the model in data/model_registry.json and consult "
        "app.core.model_registry instead (Phase 0.5.2).",
        DeprecationWarning,
        stacklevel=2,
    )
    return str(matches[-1])


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # API Keys
    GOCOLLECT_API_KEY: Optional[str] = os.getenv("GOCOLLECT_API_KEY")

    # Database
    DATABASE_URL: Optional[str] = os.getenv(
        "DATABASE_URL", "postgresql://user:pass@localhost:5434/comics"
    )

    # JWT
    JWT_SECRET_KEY: str = os.getenv(
        "JWT_SECRET_KEY", "your-secret-key-change-in-production"
    )
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = 30

    # CORS
    CORS_ORIGINS: list = ["http://localhost:3000", "http://localhost:5173"]

    # ── Model Paths ──────────────────────────────────────────
    # Override via env vars: YOLO_MODEL_PATH, M2F_MODEL_DIR, ROI_CLASSIFIER_PATH
    YOLO_MODEL_PATH: str = os.getenv("YOLO_MODEL_PATH", _find_yolo_model())
    M2F_MODEL_DIR: str = os.getenv("M2F_MODEL_DIR", _find_m2f_model())
    ROI_CLASSIFIER_PATH: str = os.getenv("ROI_CLASSIFIER_PATH", _find_roi_classifier())

    # ── Specialist YOLO Models ────────────────────────────────
    # Per-class specialist models (auto-discovered from models/specialists/).
    # Override via env var to point at a specific checkpoint.
    # Skipped (poor training results): stain
    CORNER_WEAR_SPECIALIST_PATH: Optional[str] = os.getenv(
        "CORNER_WEAR_SPECIALIST_PATH", _find_specialist_model("corner_wear")
    )
    CREASE_BEND_SPECIALIST_PATH: Optional[str] = os.getenv(
        "CREASE_BEND_SPECIALIST_PATH", _find_specialist_model("crease_bend")
    )
    TEAR_CHIP_SPECIALIST_PATH: Optional[str] = os.getenv(
        "TEAR_CHIP_SPECIALIST_PATH", _find_specialist_model("tear_chip")
    )
    WRITING_MARKING_SPECIALIST_PATH: Optional[str] = os.getenv(
        "WRITING_MARKING_SPECIALIST_PATH", _find_specialist_model("writing_marking")
    )
    SPINE_TICK_SPECIALIST_PATH: Optional[str] = os.getenv(
        "SPINE_TICK_SPECIALIST_PATH", _find_specialist_model("spine_tick")
    )
    SPINE_STRESS_SPECIALIST_PATH: Optional[str] = os.getenv(
        "SPINE_STRESS_SPECIALIST_PATH", _find_specialist_model("spine_stress")
    )

    # ── Heuristics Engine ──────────────────────────────────────
    # Three modes: "off" (disabled), "log" (observe only), "active" (routing)
    ENABLE_HEURISTICS_STAGE: str = os.getenv("ENABLE_HEURISTICS_STAGE", "off")

    # ── VLM Describe Service ──────────────────────────────────
    # Three modes: "off" (disabled), "log" (run but don't inject), "active" (inject)
    ENABLE_VLM_DESCRIBE: str = os.getenv(
        "ENABLE_VLM_DESCRIBE",
        os.getenv("ENABLE_GEMMA_DESCRIBE", "active"),
    )
    ENABLE_GEMMA_DESCRIBE: str = os.getenv("ENABLE_GEMMA_DESCRIBE", ENABLE_VLM_DESCRIBE)
    # Comma-separated list of classes to describe (empty = use default set).
    # The local premium harness uses a provider-neutral crop-level descriptor
    # before the VLM judge, so keep all supported classes enabled for audit evidence.
    VLM_DESCRIBE_CLASSES: str = os.getenv(
        "VLM_DESCRIBE_CLASSES",
        os.getenv("GEMMA_DESCRIBE_CLASSES", DEFAULT_DESCRIBE_CLASSES),
    )
    GEMMA_DESCRIBE_CLASSES: str = os.getenv(
        "GEMMA_DESCRIBE_CLASSES",
        VLM_DESCRIBE_CLASSES,
    )
    # Model used for describe calls when the provider is OpenRouter.
    VLM_DESCRIBE_MODEL: str = os.getenv(
        "VLM_DESCRIBE_MODEL",
        os.getenv("GEMMA_DESCRIBE_MODEL", "google/gemma-3-27b-it"),
    )
    GEMMA_DESCRIBE_MODEL: str = os.getenv(
        "GEMMA_DESCRIBE_MODEL", VLM_DESCRIBE_MODEL
    )
    # Slab label OCR provider seam. "lmstudio" uses a local OpenAI-compatible
    # LM Studio server and is opt-in until intake wiring is reviewed.
    SLAB_OCR_PROVIDER: str = os.getenv("SLAB_OCR_PROVIDER", "openrouter")
    SLAB_OCR_MODEL: str = os.getenv("SLAB_OCR_MODEL", GEMMA_DESCRIBE_MODEL)
    SLAB_OCR_LMSTUDIO_MODEL: str = os.getenv("SLAB_OCR_LMSTUDIO_MODEL", "")
    # Raw-cover identity OCR is a separate, default-off stage. RapidOCR models
    # are copied/downloaded lazily into this versioned, hash-verified cache;
    # importing the application never downloads model files.
    INTAKE_IDENTITY_OCR_CACHE_DIR: str = os.getenv(
        "INTAKE_IDENTITY_OCR_CACHE_DIR",
        str(_PROJECT_ROOT / "models" / "rapidocr" / "3.9.2"),
    )
    INTAKE_IDENTITY_OCR_MAX_SIDE: int = int(
        os.getenv("INTAKE_IDENTITY_OCR_MAX_SIDE", "1280")
    )
    INTAKE_VISION_ENABLED: bool = os.getenv(
        "INTAKE_VISION_ENABLED", "0"
    ).lower() in {"1", "true", "yes", "on"}
    INTAKE_VISION_MODEL: str = os.getenv("INTAKE_VISION_MODEL", "")
    INTAKE_VISION_MAX_TOKENS: int = int(
        os.getenv("INTAKE_VISION_MAX_TOKENS", "1200")
    )
    # CGC certificate lookup is an opt-in corroboration stage. Default-off so
    # live CGC requests are never made unless explicitly enabled.
    SLAB_CERT_LOOKUP_ENABLED: bool = os.getenv(
        "SLAB_CERT_LOOKUP_ENABLED", "0"
    ).lower() in {"1", "true", "yes", "on"}
    LMSTUDIO_BASE_URL: str = os.getenv("LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    # Legacy Gemma pricing aliases (per M tokens, OpenRouter).
    GEMMA_INPUT_COST_PER_MTOK: float = 0.10
    GEMMA_OUTPUT_COST_PER_MTOK: float = 0.10

    # ── VLM Cost Guardrail ────────────────────────────────────
    VLM_DAILY_BUDGET_USD: float = float(os.getenv("VLM_DAILY_BUDGET_USD", "5.00"))
    # Haiku pricing (legacy — kept for cost tracker backward compat)
    VLM_HAIKU_INPUT_COST_PER_MTOK: float = 0.80    # claude-haiku-4-5
    VLM_HAIKU_OUTPUT_COST_PER_MTOK: float = 4.00   # claude-haiku-4-5
    # Qwen2.5-VL-32B via OpenRouter
    VLM_QWEN_INPUT_COST_PER_MTOK: float = 0.20     # qwen2.5-vl-32b
    VLM_QWEN_OUTPUT_COST_PER_MTOK: float = 0.60    # qwen2.5-vl-32b

    # ── Premium Harness VLM ───────────────────────────────────
    # The harness has a compact crop-level judge path independent from the
    # legacy quick-grade VisionClient. The current premium serving default is
    # raw Qwen through LM Studio so the context window can be controlled without
    # paying Codex CLI process overhead. Ollama remains available for cloud model
    # routes such as Kimi; Codex remains available as an audit/escalation path.
    PREMIUM_VLM_PROVIDER: str = os.getenv("PREMIUM_VLM_PROVIDER", "lmstudio")
    PREMIUM_LMSTUDIO_BASE_URL: str = os.getenv(
        "PREMIUM_LMSTUDIO_BASE_URL",
        os.getenv("LMSTUDIO_BASE_URL", "http://127.0.0.1:1234"),
    )
    PREMIUM_LMSTUDIO_JUDGE_TIMEOUT_SEC: int = int(
        os.getenv("PREMIUM_LMSTUDIO_JUDGE_TIMEOUT_SEC", "300")
    )
    PREMIUM_OLLAMA_BASE_URL: str = os.getenv(
        "PREMIUM_OLLAMA_BASE_URL",
        os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
    )
    PREMIUM_OLLAMA_VLM_MODEL: str = os.getenv(
        "PREMIUM_OLLAMA_VLM_MODEL", "qwen3-vl-32b-thinking-mlx"
    )
    PREMIUM_OLLAMA_DESCRIBE_MODEL: str = os.getenv(
        "PREMIUM_OLLAMA_DESCRIBE_MODEL", "qwen3-vl-32b-thinking-mlx"
    )
    PREMIUM_OLLAMA_VLM_FALLBACK_MODELS: str = os.getenv(
        "PREMIUM_OLLAMA_VLM_FALLBACK_MODELS",
        "",
    )
    PREMIUM_OLLAMA_DESCRIBE_FALLBACK_MODELS: str = os.getenv(
        "PREMIUM_OLLAMA_DESCRIBE_FALLBACK_MODELS",
        "",
    )
    PREMIUM_OLLAMA_NUM_CTX: int = int(os.getenv("PREMIUM_OLLAMA_NUM_CTX", "4096"))
    PREMIUM_OLLAMA_NUM_BATCH: int = int(os.getenv("PREMIUM_OLLAMA_NUM_BATCH", "128"))
    PREMIUM_OLLAMA_DESCRIBE_MAX_TOKENS: int = int(
        os.getenv("PREMIUM_OLLAMA_DESCRIBE_MAX_TOKENS", "400")
    )
    PREMIUM_OLLAMA_JUDGE_MAX_TOKENS: int = int(
        os.getenv("PREMIUM_OLLAMA_JUDGE_MAX_TOKENS", "1200")
    )
    PREMIUM_CODEX_EXEC_TIMEOUT_SEC: int = int(
        os.getenv("PREMIUM_CODEX_EXEC_TIMEOUT_SEC", "900")
    )
    PREMIUM_CODEX_LOCAL_PROVIDER: str = os.getenv(
        "PREMIUM_CODEX_LOCAL_PROVIDER", "lmstudio"
    )
    PREMIUM_CODEX_IGNORE_USER_CONFIG: bool = (
        os.getenv("PREMIUM_CODEX_IGNORE_USER_CONFIG", "true").lower()
        in {"1", "true", "yes", "on"}
    )
    PREMIUM_CODEX_WORKDIR: str = os.getenv(
        "PREMIUM_CODEX_WORKDIR",
        str(_PROJECT_ROOT),
    )

    # ── VLM Provider ──────────────────────────────────────────
    VLM_PROVIDER: str = os.getenv("VLM_PROVIDER", "openrouter")
    ANTHROPIC_VISION_MODEL: str = os.getenv(
        "ANTHROPIC_VISION_MODEL", "claude-haiku-4-5-20251001"
    )
    OPENROUTER_API_KEY: Optional[str] = os.getenv("OPENROUTER_API_KEY")
    OPENROUTER_VLM_MODEL: str = os.getenv(
        "OPENROUTER_VLM_MODEL", "qwen/qwen2.5-vl-32b-instruct"
    )

    # Premium model-role policy.
    #
    # Updated 2026-06-26 after the OpenRouter role smoke:
    # local Qwen through LM Studio is the fast first-pass visual anchor,
    # Gemini 3.1 Pro is the default OpenRouter auditor/editor, and Qwen 3.7
    # Plus is the low-cost OpenRouter skeptic for targeted cloud review. These
    # are defaults, not permanent model vows; future changes should pass the
    # harness in scripts/evals first.
    PREMIUM_MODEL_ROLE_POLICY_VERSION: str = os.getenv(
        "PREMIUM_MODEL_ROLE_POLICY_VERSION", "premium-vlm-role-policy-2026-06-26"
    )
    PREMIUM_PROPOSAL_DETECTORS: str = os.getenv(
        "PREMIUM_PROPOSAL_DETECTORS", "rfdetr,yoloe,yolo_sahi"
    )
    PREMIUM_PROPOSAL_ENHANCER_PROVIDER: str = os.getenv(
        "PREMIUM_PROPOSAL_ENHANCER_PROVIDER", "openai"
    )
    PREMIUM_PROPOSAL_ENHANCER_MODEL: str = os.getenv(
        "PREMIUM_PROPOSAL_ENHANCER_MODEL", "gpt-5-mini"
    )
    PREMIUM_VLM_JUDGE_PROVIDER: str = os.getenv(
        "PREMIUM_VLM_JUDGE_PROVIDER", "openrouter"
    )
    PREMIUM_VLM_JUDGE_MODEL: str = os.getenv(
        "PREMIUM_VLM_JUDGE_MODEL", "google/gemini-3.1-pro-preview"
    )

    # DINO clean-reference anomaly proposals.
    # DINO is a frozen reference-delta proposal scout, not a grading model.
    DINO_REFERENCE_ANOMALY_ENABLED: bool = _env_bool("DINO_REFERENCE_ANOMALY_ENABLED", False)
    DINO_REFERENCE_MODEL_ID: str = os.getenv(
        "DINO_REFERENCE_MODEL_ID", "facebook/dinov3-vits16-pretrain-lvd1689m"
    )
    DINO_REFERENCE_PROPOSAL_SOURCE: str = os.getenv(
        "DINO_REFERENCE_PROPOSAL_SOURCE", "dino_reference_delta"
    )
    DINO_REFERENCE_PROPOSAL_MODE: str = os.getenv(
        "DINO_REFERENCE_PROPOSAL_MODE", "component"
    )
    DINO_REFERENCE_MIN_PERCENTILE: float = float(
        os.getenv("DINO_REFERENCE_MIN_PERCENTILE", "75")
    )
    DINO_REFERENCE_MIN_SCORE: float = float(
        os.getenv("DINO_REFERENCE_MIN_SCORE", "0.02")
    )
    DINO_REFERENCE_PROPOSAL_CONFIDENCE: float = float(
        os.getenv("DINO_REFERENCE_PROPOSAL_CONFIDENCE", "0.35")
    )
    DINO_REFERENCE_MAX_PROPOSALS_PER_VIEW: int = int(
        os.getenv("DINO_REFERENCE_MAX_PROPOSALS_PER_VIEW", "10")
    )
    DINO_REFERENCE_COMPONENT_MIN_OVERLAP: float = float(
        os.getenv("DINO_REFERENCE_COMPONENT_MIN_OVERLAP", "0.45")
    )
    DINO_REFERENCE_COMPONENT_PAD: float = float(
        os.getenv("DINO_REFERENCE_COMPONENT_PAD", "0.0")
    )
    DINO_REFERENCE_COMPONENT_MAX_AREA: float = float(
        os.getenv("DINO_REFERENCE_COMPONENT_MAX_AREA", "0.15")
    )
    DINO_REFERENCE_STITCHED_SEED_SCORE: float = float(
        os.getenv("DINO_REFERENCE_STITCHED_SEED_SCORE", "0.08")
    )
    DINO_REFERENCE_STITCHED_GROW_SCORE: float = float(
        os.getenv("DINO_REFERENCE_STITCHED_GROW_SCORE", "0.02")
    )
    DINO_REFERENCE_STITCHED_MIN_PATCHES: int = int(
        os.getenv("DINO_REFERENCE_STITCHED_MIN_PATCHES", "2")
    )
    DINO_REFERENCE_IMAGE_SIZE: int = int(
        os.getenv("DINO_REFERENCE_IMAGE_SIZE", "448")
    )
    DINO_REFERENCE_TILE_SIZE: int = int(
        os.getenv("DINO_REFERENCE_TILE_SIZE", "336")
    )
    DINO_REFERENCE_TILE_OVERLAP: float = float(
        os.getenv("DINO_REFERENCE_TILE_OVERLAP", "0.5")
    )
    DINO_REFERENCE_ALIGN: bool = _env_bool("DINO_REFERENCE_ALIGN", True)
    DINO_REFERENCE_REQUIRE_ALIGNMENT: bool = _env_bool(
        "DINO_REFERENCE_REQUIRE_ALIGNMENT", True
    )
    DINO_REFERENCE_MIN_INLIER_RATIO: float = float(
        os.getenv("DINO_REFERENCE_MIN_INLIER_RATIO", "0.20")
    )
    DINO_REFERENCE_MAX_REPROJECTION_ERROR: float = float(
        os.getenv("DINO_REFERENCE_MAX_REPROJECTION_ERROR", "5.0")
    )
    DINO_REFERENCE_MIN_MATCH_COVERAGE: float = float(
        os.getenv("DINO_REFERENCE_MIN_MATCH_COVERAGE", "0.50")
    )
    DINO_REFERENCE_ALLOW_UPSCALE: bool = _env_bool("DINO_REFERENCE_ALLOW_UPSCALE", True)
    DINO_REFERENCE_CACHE_DIR: str = os.getenv(
        "DINO_REFERENCE_CACHE_DIR",
        str(_APP_ROOT / "data" / "dino_reference_cache"),
    )
    DINO_REFERENCE_MAX_MEMORY_CACHE_ENTRIES: int = int(
        os.getenv("DINO_REFERENCE_MAX_MEMORY_CACHE_ENTRIES", "128")
    )
    DINO_REFERENCE_MAX_DISK_CACHE_MB: float = float(
        os.getenv("DINO_REFERENCE_MAX_DISK_CACHE_MB", "2048")
    )
    DINO_REFERENCE_HEATMAP_DIR: str = os.getenv(
        "DINO_REFERENCE_HEATMAP_DIR",
        str(_APP_ROOT / "data" / "dino_reference_heatmaps"),
    )
    DINO_REFERENCE_PERSIST_HEATMAPS: bool = _env_bool(
        "DINO_REFERENCE_PERSIST_HEATMAPS", False
    )
    DINO_REFERENCE_DEVICE: str = os.getenv("DINO_REFERENCE_DEVICE", "auto")

    class Config:
        env_file = ".env"
        case_sensitive = True
        extra = "ignore"  # Allow extra env vars from .env


settings = Settings()
