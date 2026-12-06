from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Security boundaries
    max_image_size_mb: int = 10
    allowed_image_types: list[str] = ["image/jpeg", "image/png"]

    bind_host: str = "127.0.0.1"
    bind_port: int = 5031

    # Privacy/networking
    enable_networking: bool = False  # any outbound HTTP
    log_level: str = "INFO"
    # Live pricing feature flags
    live_pricing_enabled: bool = False
    live_pricing_mode: str = "stub"  # 'stub' or 'real'
    pricing_provider_key: str | None = None
    pricing_cache_ttl_seconds: int = 3600

    # eBay API Configuration
    ebay_api_env: str = "sandbox"  # 'sandbox' or 'production'
    ebay_app_id: str | None = None
    ebay_dev_id: str | None = None
    ebay_cert_id: str | None = None

    # Vision Model Integration
    vision_model_enabled: bool = True
    vlm_provider: str = "openrouter"  # "openrouter", "anthropic", or "ollama"
    ollama_base_url: str = "http://localhost:11434"
    vision_model_name: str = "qwen3-vl:235b-cloud"
    anthropic_api_key: str | None = None
    anthropic_vision_model: str = "claude-haiku-4-5-20251001"
    openrouter_api_key: str | None = None
    openrouter_vlm_model: str = "qwen/qwen2.5-vl-32b-instruct"
    premium_model_role_policy_version: str = "premium-vlm-role-policy-2026-05-23"
    premium_proposal_detectors: str = "rfdetr,yoloe,yolo_sahi"
    premium_proposal_enhancer_provider: str = "openai"
    premium_proposal_enhancer_model: str = "gpt-5-mini"
    premium_vlm_judge_provider: str = "openrouter"
    premium_vlm_judge_model: str = "google/gemini-3.1-flash-image-preview"
    dino_reference_anomaly_enabled: bool = False
    dino_reference_model_id: str = "facebook/dinov3-vits16-pretrain-lvd1689m"
    dino_reference_proposal_source: str = "dino_reference_delta"
    dino_reference_proposal_mode: str = "component"
    dino_reference_min_percentile: float = 75.0
    dino_reference_max_proposals_per_view: int = 10
    dino_reference_component_min_overlap: float = 0.45
    dino_reference_component_pad: float = 0.0
    dino_reference_image_size: int = 448
    dino_reference_tile_size: int = 336
    dino_reference_tile_overlap: float = 0.5
    dino_reference_align: bool = True
    dino_reference_allow_upscale: bool = True
    dino_reference_cache_dir: str = "data/dino_reference_cache"
    dino_reference_max_memory_cache_entries: int = 128
    dino_reference_device: str = "auto"

    # YOLO Model Configuration
    yolo_model_tier: str = "quick"  # "quick" for YOLOv26s, "premium" for YOLOv26m
    use_sahi: bool = False  # Enable SAHI tiled inference for small defect detection

    # eBay Settings
    ebay_sbx_app_id: str | None = None

    # GoCollect API
    gocollect_api_key: str | None = None

    # Pydantic v2 config (replaces deprecated class Config)
    # extra="ignore" allows env vars not defined in this model (e.g., DATABASE_URL, GCD_DATABASE_URL, API keys)
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @field_validator("bind_host")
    @classmethod
    def validate_bind_host(cls, v: str) -> str:
        allowed = ("127.0.0.1", "localhost", "0.0.0.0")
        if v not in allowed:
            raise ValueError(f"bind_host must be one of {allowed}")
        return v

    @field_validator("max_image_size_mb")
    @classmethod
    def validate_image_size(cls, v: int) -> int:
        if v > 50:  # Reasonable upper bound
            raise ValueError("Max image size cannot exceed 50MB")
        return v
