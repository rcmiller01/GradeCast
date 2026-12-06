"""
Variant Correction Models.

Stores user corrections when they change the identified edition/variant.
Used for future model training and feedback loops.
"""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class VariantCorrection(BaseModel):
    """
    Records when a user corrects the system's variant identification.

    This data can be used to:
    1. Improve future variant detection models
    2. Build a correction dataset for retraining
    3. Track common misidentifications
    """

    # Image identification
    image_hash: str = Field(description="SHA256 hash of the image for deduplication")
    comic_id: Optional[str] = Field(
        default=None, description="Session or comic ID if available"
    )

    # Original identification
    original_gcd_id: Optional[int] = Field(
        default=None, description="GCD issue ID originally suggested"
    )
    original_title: Optional[str] = Field(
        default=None, description="Title originally shown to user"
    )
    original_confidence: Optional[float] = Field(
        default=None, description="Confidence of original identification"
    )

    # User correction
    corrected_gcd_id: int = Field(description="GCD issue ID selected by user")
    corrected_title: str = Field(description="Title of the corrected selection")

    # Metadata
    timestamp: datetime = Field(default_factory=datetime.now)
    user_id: Optional[str] = Field(default=None, description="User ID if available")
    source_view: Optional[str] = Field(
        default=None, description="Which view the identification was from"
    )


class VariantCorrectionCreate(BaseModel):
    """Request model for creating a variant correction."""

    image_hash: str
    comic_id: Optional[str] = None
    original_gcd_id: Optional[int] = None
    original_title: Optional[str] = None
    original_confidence: Optional[float] = None
    corrected_gcd_id: int
    corrected_title: str
    source_view: Optional[str] = None
