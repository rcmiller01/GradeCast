"""
Inventory & Listing Models

Phase 2.5+: Premium multi-channel listing generator.
Supports eBay, Shopify, Etsy, and CSV export.
"""

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field
from app.core.type_guards import FloatNotBool, IntNotBool

# =============================================================================
# Enums
# =============================================================================


class ListingChannel(str, Enum):
    """Supported listing channels."""

    ebay = "ebay"
    etsy = "etsy"
    shopify = "shopify"
    csv = "csv"


class ListingStatus(str, Enum):
    """Listing draft status."""

    draft = "draft"
    ready = "ready"
    published = "published"
    failed = "failed"
    cancelled = "cancelled"


class ConditionCategory(str, Enum):
    """Simplified condition categories for listings."""

    mint = "mint"  # 9.4+
    near_mint = "near_mint"  # 8.0-9.2
    very_fine = "very_fine"  # 6.0-7.5
    fine = "fine"  # 4.0-5.5
    good = "good"  # 2.0-3.5
    fair = "fair"  # 0.5-1.8


# =============================================================================
# Inventory Item
# =============================================================================


class InventoryImage(BaseModel):
    """Image attached to an inventory item."""

    id: str
    url: Optional[str] = None  # Remote URL if uploaded
    local_path: Optional[str] = None  # Local path if not yet uploaded
    role: str = "front"  # front, back, interior, closeup, etc.
    order: IntNotBool = 0
    width: Optional[IntNotBool] = None
    height: Optional[IntNotBool] = None


class ConditionProfile(BaseModel):
    """Condition intelligence output for an item."""

    grade_estimate: str  # e.g., "8.5"
    grade_min: Optional[str] = None
    grade_max: Optional[str] = None
    condition_category: ConditionCategory
    key_defects: List[str] = []  # Human-readable defect list
    pressable_defects: List[str] = []
    non_pressable_defects: List[str] = []
    pressing_recommended: bool = False
    potential_grade: Optional[str] = None
    confidence: FloatNotBool = 0.0


class OwnerMetadata(BaseModel):
    """Owner/acquisition information."""

    purchase_price: Optional[FloatNotBool] = None
    purchase_date: Optional[datetime] = None
    acquisition_source: Optional[str] = None  # lcs, ebay, convention, etc.
    cert_number: Optional[str] = None  # CGC/CBCS cert if graded
    notes: Optional[str] = None
    location: Optional[str] = None  # Storage location
    for_sale: bool = False
    asking_price: Optional[FloatNotBool] = None


class InventoryItem(BaseModel):
    """
    Central inventory record.

    Created when a book is scanned/graded. Becomes the source of truth
    for all listings across channels.
    """

    id: str
    user_id: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    # Comic identity (from GCD/identification)
    issue_id: str  # Normalized GCD or internal canonical ID
    series_name: str
    issue_number: str
    publisher: str
    publication_year: Optional[str] = None

    # Variant information
    variant_type: Optional[str] = None  # newsstand, direct, etc.
    variant_description: Optional[str] = None
    variant_flags: List[str] = []  # mark_jewelers, canadian_price, etc.

    # Condition (from grading)
    condition_profile: Optional[ConditionProfile] = None
    is_slabbed: bool = False
    slab_company: Optional[str] = None  # CGC, CBCS, etc.
    slab_grade: Optional[str] = None
    slab_cert: Optional[str] = None

    # Images
    images: List[InventoryImage] = []

    # Owner metadata
    owner_metadata: OwnerMetadata = Field(default_factory=OwnerMetadata)

    # Pricing
    estimated_value: Optional[float] = None
    value_source: Optional[str] = None  # ebay_comps, gocollect, manual
    value_updated_at: Optional[datetime] = None

    # Status
    status: str = "in_collection"  # in_collection, listed, sold, traded

    class Config:
        json_encoders = {datetime: lambda v: v.isoformat()}


# =============================================================================
# Channel Connection (OAuth)
# =============================================================================


class ChannelConnection(BaseModel):
    """
    OAuth connection to a selling channel.
    Stores tokens and seller preferences.
    """

    id: str
    user_id: str
    provider: ListingChannel
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    # OAuth tokens
    access_token: Optional[str] = None
    refresh_token: Optional[str] = None
    token_expires_at: Optional[datetime] = None
    scopes: List[str] = []

    # Provider-specific IDs
    seller_id: Optional[str] = None
    shop_id: Optional[str] = None  # Shopify/Etsy shop

    # Seller preferences
    preferences: Dict[str, Any] = {}
    # eBay: shipping_policy_id, return_policy_id, payment_policy_id, location
    # Shopify: default_collection, inventory_location_id
    # Etsy: shipping_template_id, shop_section_id

    # Status
    is_active: bool = True
    last_sync_at: Optional[datetime] = None
    sync_error: Optional[str] = None


# =============================================================================
# Listing Draft
# =============================================================================


class ListingPricing(BaseModel):
    """Pricing information for a listing."""

    price: FloatNotBool
    currency: str = "USD"
    price_type: str = "fixed"  # fixed, auction
    starting_bid: Optional[FloatNotBool] = None  # For auctions
    reserve_price: Optional[FloatNotBool] = None
    best_offer_enabled: bool = False
    best_offer_auto_accept: Optional[FloatNotBool] = None
    best_offer_auto_decline: Optional[FloatNotBool] = None


class ListingShipping(BaseModel):
    """Shipping configuration for a listing."""

    template_id: Optional[str] = None  # Provider's shipping template
    domestic_service: Optional[str] = None
    domestic_cost: Optional[FloatNotBool] = None
    international_service: Optional[str] = None
    international_cost: Optional[FloatNotBool] = None
    handling_time: IntNotBool = 1  # Days
    package_weight_oz: FloatNotBool = 8.0
    free_shipping: bool = False


class ListingDraft(BaseModel):
    """
    A listing draft for a specific channel.

    Generated from an InventoryItem, edited by user, then published.
    """

    id: str
    user_id: str
    inventory_item_id: str
    provider: ListingChannel
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    # Listing content
    title: str
    subtitle: Optional[str] = None
    description: str
    condition_description: Optional[str] = None

    # Pricing
    pricing: ListingPricing

    # Shipping
    shipping: ListingShipping = Field(default_factory=ListingShipping)

    # Images (ordered for this listing)
    image_ids: List[str] = []  # References to InventoryImage.id

    # Category/tags
    category_id: Optional[str] = None
    category_name: Optional[str] = None
    tags: List[str] = []

    # Provider-specific payload (fully formed API payload)
    provider_payload: Dict[str, Any] = {}

    # Status
    status: ListingStatus = ListingStatus.draft

    # Published info
    published_listing_id: Optional[str] = None
    published_url: Optional[str] = None
    published_at: Optional[datetime] = None

    # Errors
    last_error: Optional[str] = None
    error_details: Optional[Dict[str, Any]] = None

    class Config:
        json_encoders = {datetime: lambda v: v.isoformat()}


# =============================================================================
# Listing Templates
# =============================================================================


class ListingTemplate(BaseModel):
    """
    Reusable listing template.

    User creates templates with their preferred settings,
    then applies them when creating listings.
    """

    id: str
    user_id: str
    name: str
    provider: Optional[ListingChannel] = None  # None = universal

    # Title template (supports placeholders)
    title_template: str = "{series_name} #{issue_number} - {grade} - {variant}"

    # Description template (supports placeholders + condition blocks)
    description_template: str = ""

    # Default pricing
    pricing_strategy: str = "market"  # market, fixed, markup_percent
    markup_percent: FloatNotBool = 10.0
    minimum_price: FloatNotBool = 5.0

    # Default shipping
    shipping: ListingShipping = Field(default_factory=ListingShipping)

    # Tags to always include
    default_tags: List[str] = []

    # Provider-specific defaults
    provider_defaults: Dict[str, Any] = {}

    is_default: bool = False
    created_at: datetime = Field(default_factory=datetime.utcnow)


# =============================================================================
# CSV Export Schema
# =============================================================================


class CSVExportRow(BaseModel):
    """
    Generic CSV export row.

    Maps to common marketplace CSV import formats.
    """

    # Required fields
    title: str
    description: str
    price: float
    quantity: int = 1
    sku: Optional[str] = None

    # Comic-specific
    series_name: Optional[str] = None
    issue_number: Optional[str] = None
    publisher: Optional[str] = None
    year: Optional[str] = None
    condition: Optional[str] = None
    variant: Optional[str] = None

    # Categorization
    category: Optional[str] = None
    tags: Optional[str] = None  # Comma-separated

    # Images (URLs or paths)
    image_1: Optional[str] = None
    image_2: Optional[str] = None
    image_3: Optional[str] = None
    image_4: Optional[str] = None

    # Shipping
    weight_oz: Optional[float] = None
    shipping_template: Optional[str] = None

    # Identifiers
    barcode: Optional[str] = None  # UPC if available
    internal_id: Optional[str] = None
