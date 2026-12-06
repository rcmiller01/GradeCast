from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Dict, Optional

from pydantic import BaseModel, ConfigDict


class PriceSource(str, Enum):
    static = "static"
    live = "live"
    mixed = "mixed"


class PriceData(BaseModel):
    issue: str
    grade: str
    current_price: float
    source: PriceSource
    last_updated: datetime
    stale: bool = False
    sources: Optional[Dict[str, float]] = None
    value_status: str = "ok"  # "ok" | "no_match" | "api_error" | "insufficient_comps"
    status_reason: Optional[str] = None

    # Pydantic v2 config (replaces deprecated class Config)
    model_config = ConfigDict(use_enum_values=True)
