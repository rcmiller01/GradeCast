from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.api.dependencies import get_user_config_store
from app.core.user_config import (
    PricingSettings,
    ThresholdSettings,
    UserConfig,
    UserConfigStore,
)

router = APIRouter(prefix="/config", tags=["config"])


class ConfigUpdateRequest(BaseModel):
    mode: str | None = None
    pricing_settings: PricingSettings | None = None
    thresholds: ThresholdSettings | None = None


@router.get("")
def get_config(config_store: UserConfigStore = Depends(get_user_config_store)):
    return config_store.get_config().model_dump()


@router.post("")
def update_config(
    body: ConfigUpdateRequest,
    config_store: UserConfigStore = Depends(get_user_config_store),
):
    current_config = config_store.get_config()

    # Merge updates
    new_config = UserConfig(
        mode=body.mode if body.mode is not None else current_config.mode,
        pricing_settings=(
            body.pricing_settings
            if body.pricing_settings is not None
            else current_config.pricing_settings
        ),
        thresholds=(
            body.thresholds
            if body.thresholds is not None
            else current_config.thresholds
        ),
    )

    return config_store.update_config(new_config).model_dump()
