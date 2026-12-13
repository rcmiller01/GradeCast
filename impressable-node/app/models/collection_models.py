"""
Collection Manager Models.

Database models for comic collection management with three distinct states:
- Owned: Comics in inventory
- Wishlist: Comics wanted for acquisition
- Disposition: Comics that have been sold/traded

Each state has its own details table with relevant metadata.
"""

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field
from app.core.type_guards import FloatNotBool, IntNotBool


class CollectionState(str, Enum):
    """The three distinct collection states."""

    OWNED = "owned"
    WISHLIST = "wishlist"
    DISPOSED = "disposed"


class AcquisitionSource(str, Enum):
    """How a comic was acquired."""

    PURCHASE_LCS = "purchase_lcs"  # Local comic shop
    PURCHASE_ONLINE = "purchase_online"  # eBay, online retailers
    PURCHASE_CONVENTION = "purchase_convention"
    TRADE = "trade"
    GIFT = "gift"
    INHERITANCE = "inheritance"
    FOUND = "found"
    OTHER = "other"


class SaleChannel(str, Enum):
    """Where a comic was sold."""

    EBAY = "ebay"
    LCS = "lcs"
    CONVENTION = "convention"
    FACEBOOK = "facebook"
    PRIVATE = "private"
    AUCTION_HOUSE = "auction_house"
    TRADE = "trade"
    OTHER = "other"


# ============================================================================
# Core Collection Item
# ============================================================================


@dataclass
class CollectionItem:
    """
    A comic in the user's collection.

    Can be in one of three states: owned, wishlist, or disposed.
    Links to GCD for canonical identity when available.
    """

    id: Optional[str] = None
    user_id: Optional[str] = None

    # Core comic identity
    title: str = ""
    issue_number: str = ""
    publisher: str = ""
    year: Optional[int] = None
    volume: Optional[int] = None
    variant: Optional[str] = None

    # External references
    gcd_issue_id: Optional[int] = None
    metron_id: Optional[str] = None
    barcode: Optional[str] = None

    # Collection state
    state: CollectionState = CollectionState.OWNED

    # Copy tracking (support multiple physical copies of same issue)
    copy_id: Optional[str] = None  # Unique ID for this physical copy
    instance_id: Optional[str] = None  # Alias for copy_id

    # Grading state (for tier enforcement)
    grading_state: str = "fuzzy"
    grade: Optional[float] = None
    previous_grade: Optional[float] = None
    grade_source: Optional[str] = None
    grade_confidence: Optional[float] = None
    job_id: Optional[str] = None
    fmv_value: Optional[float] = None
    capture_submission_id: Optional[str] = None

    # The owner's own entries, and the slab's number. Edited through the collection edit op (alpha M2.4).
    purchase_price: Optional[float] = None
    purchase_date: Optional[datetime] = None
    location: Optional[str] = None
    certification_number: Optional[str] = None

    # Cover image (stored locally or URL)
    cover_image_path: Optional[str] = None
    cover_image_url: Optional[str] = None

    # Timestamps
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)

    # User notes
    notes: Optional[str] = None
    tags: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary, handling enums and dates."""
        result = asdict(self)
        result["state"] = self.state.value
        result["created_at"] = self.created_at.isoformat() if self.created_at else None
        result["updated_at"] = self.updated_at.isoformat() if self.updated_at else None
        result["purchase_date"] = self.purchase_date.isoformat() if self.purchase_date else None
        return result

    @property
    def display_name(self) -> str:
        """Human-readable name for the comic."""
        parts = [self.title]
        if self.issue_number:
            parts.append(f"#{self.issue_number}")
        if self.variant:
            parts.append(f"({self.variant})")
        return " ".join(parts)


# ============================================================================
# State-Specific Details
# ============================================================================


@dataclass
class OwnedItemDetails:
    """
    Details specific to owned comics.

    Tracks acquisition info, current condition, and storage location.
    """

    collection_item_id: int

    # Acquisition info
    acquisition_date: Optional[date] = None
    acquisition_cost: Optional[Decimal] = None
    acquisition_source: AcquisitionSource = AcquisitionSource.OTHER
    acquisition_notes: Optional[str] = None

    # Condition tracking
    condition_profile_id: Optional[int] = None  # Link to ConditionProfile
    raw_grade: Optional[float] = None  # If user assigned a grade
    is_slabbed: bool = False
    slab_grade: Optional[float] = None
    slab_company: Optional[str] = None  # CGC, CBCS, etc.
    slab_cert_number: Optional[str] = None
    slab_service: Optional[str] = None  # cgc, cbcs, pgx
    cert_no: Optional[str] = None
    label_grade: Optional[str] = None
    label_page_quality: Optional[str] = None
    label_restoration: Optional[str] = None
    label_variant_notes: List[str] = field(default_factory=list)
    label_raw_lines: List[str] = field(default_factory=list)
    label_confidence: Optional[float] = None
    metadata_source: Optional[str] = None
    grade_mismatch: bool = False

    # Storage
    location: Optional[str] = None  # "Box 3", "Display case", etc.
    bag_and_board: bool = True

    # Insurance
    insured_value: Optional[Decimal] = None
    insurance_date: Optional[date] = None

    def to_dict(self) -> Dict[str, Any]:
        result = asdict(self)
        result["acquisition_source"] = self.acquisition_source.value
        result["acquisition_date"] = (
            self.acquisition_date.isoformat() if self.acquisition_date else None
        )
        result["acquisition_cost"] = (
            float(self.acquisition_cost) if self.acquisition_cost else None
        )
        result["insured_value"] = (
            float(self.insured_value) if self.insured_value else None
        )
        result["insurance_date"] = (
            self.insurance_date.isoformat() if self.insurance_date else None
        )
        return result


@dataclass
class WishlistDetails:
    """
    Details specific to wishlist items.

    Tracks target criteria and alert preferences.
    """

    collection_item_id: int

    # Target criteria
    target_grade_min: Optional[float] = None
    target_grade_max: Optional[float] = None
    target_price_max: Optional[Decimal] = None
    accept_slabbed: bool = True
    accept_raw: bool = True

    # Priority
    priority: int = 5  # 1-10, higher = more wanted

    # Alerts
    alert_enabled: bool = True
    alert_email: bool = True
    alert_push: bool = False

    # Why we want it
    reason: Optional[str] = None  # "Key issue", "Complete run", etc.

    def to_dict(self) -> Dict[str, Any]:
        result = asdict(self)
        result["target_price_max"] = (
            float(self.target_price_max) if self.target_price_max else None
        )
        return result


@dataclass
class DispositionDetails:
    """
    Details specific to disposed (sold/traded) comics.

    Tracks sale info and calculates profit/loss.
    """

    collection_item_id: int

    # Sale info
    sale_date: Optional[date] = None
    sale_price: Optional[Decimal] = None
    sale_channel: SaleChannel = SaleChannel.OTHER
    buyer_info: Optional[str] = None  # Username, name, etc.

    # Fees
    platform_fees: Optional[Decimal] = None
    shipping_cost: Optional[Decimal] = None

    # Original cost (for ROI calculation)
    original_acquisition_cost: Optional[Decimal] = None
    original_acquisition_date: Optional[date] = None

    # Condition at sale
    condition_at_sale: Optional[str] = None  # Description or grade

    def to_dict(self) -> Dict[str, Any]:
        result = asdict(self)
        result["sale_channel"] = self.sale_channel.value
        result["sale_date"] = self.sale_date.isoformat() if self.sale_date else None
        result["sale_price"] = float(self.sale_price) if self.sale_price else None
        result["platform_fees"] = (
            float(self.platform_fees) if self.platform_fees else None
        )
        result["shipping_cost"] = (
            float(self.shipping_cost) if self.shipping_cost else None
        )
        result["original_acquisition_cost"] = (
            float(self.original_acquisition_cost)
            if self.original_acquisition_cost
            else None
        )
        result["original_acquisition_date"] = (
            self.original_acquisition_date.isoformat()
            if self.original_acquisition_date
            else None
        )
        return result

    @property
    def net_sale_price(self) -> Optional[Decimal]:
        """Sale price minus fees and shipping."""
        if self.sale_price is None:
            return None
        fees = (self.platform_fees or Decimal(0)) + (self.shipping_cost or Decimal(0))
        return self.sale_price - fees

    @property
    def profit_loss(self) -> Optional[Decimal]:
        """Net profit or loss from the sale."""
        net = self.net_sale_price
        if net is None or self.original_acquisition_cost is None:
            return None
        return net - self.original_acquisition_cost

    @property
    def roi_percent(self) -> Optional[float]:
        """Return on investment as a percentage."""
        pl = self.profit_loss
        if (
            pl is None
            or self.original_acquisition_cost is None
            or self.original_acquisition_cost == 0
        ):
            return None
        return float((pl / self.original_acquisition_cost) * 100)


# ============================================================================
# Pydantic Request/Response Models (for API)
# ============================================================================


class CollectionItemCreate(BaseModel):
    """Request model for creating a collection item."""

    title: str
    issue_number: str = ""
    publisher: str = ""
    year: Optional[IntNotBool] = None
    volume: Optional[IntNotBool] = None
    variant: Optional[str] = None
    gcd_issue_id: Optional[IntNotBool] = None
    state: CollectionState = CollectionState.OWNED
    notes: Optional[str] = None
    tags: List[str] = Field(default_factory=list)


class CollectionItemUpdate(BaseModel):
    """Request model for updating a collection item."""

    title: Optional[str] = None
    issue_number: Optional[str] = None
    publisher: Optional[str] = None
    year: Optional[IntNotBool] = None
    volume: Optional[IntNotBool] = None
    variant: Optional[str] = None
    gcd_issue_id: Optional[IntNotBool] = None
    state: Optional[CollectionState] = None
    notes: Optional[str] = None
    tags: Optional[List[str]] = None


class OwnedDetailsCreate(BaseModel):
    """Request model for owned item details."""

    acquisition_date: Optional[date] = None
    acquisition_cost: Optional[FloatNotBool] = None
    acquisition_source: AcquisitionSource = AcquisitionSource.OTHER
    acquisition_notes: Optional[str] = None
    raw_grade: Optional[FloatNotBool] = None
    is_slabbed: bool = False
    slab_grade: Optional[FloatNotBool] = None
    slab_company: Optional[str] = None
    slab_cert_number: Optional[str] = None
    slab_service: Optional[str] = None
    cert_no: Optional[str] = None
    label_grade: Optional[str] = None
    label_page_quality: Optional[str] = None
    label_restoration: Optional[str] = None
    label_variant_notes: List[str] = Field(default_factory=list)
    label_raw_lines: List[str] = Field(default_factory=list)
    label_confidence: Optional[FloatNotBool] = None
    metadata_source: Optional[str] = None
    grade_mismatch: bool = False
    location: Optional[str] = None


class WishlistDetailsCreate(BaseModel):
    """Request model for wishlist item details."""

    target_grade_min: Optional[FloatNotBool] = None
    target_grade_max: Optional[FloatNotBool] = None
    target_price_max: Optional[FloatNotBool] = None
    priority: IntNotBool = 5
    alert_enabled: bool = True
    reason: Optional[str] = None


class DispositionDetailsCreate(BaseModel):
    """Request model for disposition details."""

    sale_date: Optional[date] = None
    sale_price: Optional[float] = None
    sale_channel: SaleChannel = SaleChannel.OTHER
    buyer_info: Optional[str] = None
    platform_fees: Optional[float] = None
    shipping_cost: Optional[float] = None
    original_acquisition_cost: Optional[float] = None


class CollectionItemResponse(BaseModel):
    """Response model for a collection item with details."""

    item: Dict[str, Any]
    owned_details: Optional[Dict[str, Any]] = None
    wishlist_details: Optional[Dict[str, Any]] = None
    disposition_details: Optional[Dict[str, Any]] = None


class CollectionStats(BaseModel):
    """Portfolio statistics."""

    total_items: int = 0
    owned_count: int = 0
    wishlist_count: int = 0
    disposed_count: int = 0
    total_acquisition_cost: float = 0.0
    total_sale_revenue: float = 0.0
    total_profit_loss: float = 0.0
    estimated_current_value: Optional[float] = None
