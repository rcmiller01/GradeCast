from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel
from app.core.type_guards import FloatNotBool


class PressOutcome(str, Enum):
    IMPROVED = "improved"
    SAME = "same"
    WORSE = "worse"
    UNKNOWN = "unknown"


class CommunityResult(BaseModel):
    hashed_user_id: str
    defect_type: str
    before_grade: FloatNotBool
    after_grade: Optional[FloatNotBool] = None
    press_outcome: PressOutcome
    timestamp: datetime = datetime.now()
