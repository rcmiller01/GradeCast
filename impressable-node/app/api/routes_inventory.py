"""
Inventory Management API routes.

Phase 2.5+: Premium multi-channel listing generator.
"""

import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from app.models.inventory import (
    ConditionCategory,
    ConditionProfile,
    CSVExportRow,
    InventoryImage,
    InventoryItem,
    ListingChannel,
    ListingDraft,
    ListingPricing,
    ListingShipping,
    ListingStatus,
    ListingTemplate,
    OwnerMetadata,
)

router = APIRouter(prefix="/inventory", tags=["Inventory"])

# In-memory stores (would be database in production)
_inventory_items: Dict[str, InventoryItem] = {}
_listing_drafts: Dict[str, ListingDraft] = {}
_listing_templates: Dict[str, ListingTemplate] = {}


# =============================================================================
# Request/Response Models
# =============================================================================


class CreateInventoryItemRequest(BaseModel):
    """Request to create an inventory item."""

    user_id: str
    issue_id: str
    series_name: str
    issue_number: str
    publisher: str
    publication_year: Optional[str] = None
    variant_type: Optional[str] = None
    variant_description: Optional[str] = None
    variant_flags: List[str] = []
    condition_profile: Optional[ConditionProfile] = None
    is_slabbed: bool = False
    slab_company: Optional[str] = None
    slab_grade: Optional[str] = None
    slab_cert: Optional[str] = None
    images: List[InventoryImage] = []
    owner_metadata: Optional[OwnerMetadata] = None


class CreateListingDraftRequest(BaseModel):
    """Request to generate a listing draft."""

    inventory_item_id: str
    provider: ListingChannel
    template_id: Optional[str] = None
    pricing: Optional[ListingPricing] = None
    shipping: Optional[ListingShipping] = None


class UpdateListingDraftRequest(BaseModel):
    """Request to update a listing draft."""

    title: Optional[str] = None
    subtitle: Optional[str] = None
    description: Optional[str] = None
    pricing: Optional[ListingPricing] = None
    shipping: Optional[ListingShipping] = None
    image_ids: Optional[List[str]] = None
    tags: Optional[List[str]] = None


class CSVExportRequest(BaseModel):
    """Request to export items as CSV."""

    inventory_item_ids: List[str]
    format: str = "generic"  # generic, shopify, ebay


# =============================================================================
# Inventory Item Endpoints
# =============================================================================


@router.post("/items", response_model=InventoryItem, summary="Create inventory item")
async def create_inventory_item(request: CreateInventoryItemRequest):
    """
    Create a new inventory item from a graded comic.

    This is typically called after scanning/grading a book.
    """
    item_id = str(uuid.uuid4())

    item = InventoryItem(
        id=item_id,
        user_id=request.user_id,
        issue_id=request.issue_id,
        series_name=request.series_name,
        issue_number=request.issue_number,
        publisher=request.publisher,
        publication_year=request.publication_year,
        variant_type=request.variant_type,
        variant_description=request.variant_description,
        variant_flags=request.variant_flags,
        condition_profile=request.condition_profile,
        is_slabbed=request.is_slabbed,
        slab_company=request.slab_company,
        slab_grade=request.slab_grade,
        slab_cert=request.slab_cert,
        images=request.images,
        owner_metadata=request.owner_metadata or OwnerMetadata(),
    )

    _inventory_items[item_id] = item
    return item


@router.get(
    "/items", response_model=List[InventoryItem], summary="List inventory items"
)
async def list_inventory_items(
    user_id: str = Query(..., description="User ID"),
    status: Optional[str] = Query(None, description="Filter by status"),
    for_sale: Optional[bool] = Query(None, description="Filter for sale items"),
    limit: int = Query(50, le=100),
    offset: int = Query(0),
):
    """
    List inventory items for a user.
    """
    items = [i for i in _inventory_items.values() if i.user_id == user_id]

    if status:
        items = [i for i in items if i.status == status]

    if for_sale is not None:
        items = [i for i in items if i.owner_metadata.for_sale == for_sale]

    # Sort by created_at descending
    items.sort(key=lambda x: x.created_at, reverse=True)

    return items[offset : offset + limit]


@router.get(
    "/items/{item_id}", response_model=InventoryItem, summary="Get inventory item"
)
async def get_inventory_item(item_id: str):
    """Get a specific inventory item."""
    if item_id not in _inventory_items:
        raise HTTPException(status_code=404, detail="Inventory item not found")
    return _inventory_items[item_id]


@router.patch(
    "/items/{item_id}", response_model=InventoryItem, summary="Update inventory item"
)
async def update_inventory_item(item_id: str, updates: Dict[str, Any]):
    """Update an inventory item."""
    if item_id not in _inventory_items:
        raise HTTPException(status_code=404, detail="Inventory item not found")

    item = _inventory_items[item_id]
    item_dict = item.dict()

    # Apply updates
    for key, value in updates.items():
        if key in item_dict and key not in ["id", "user_id", "created_at"]:
            item_dict[key] = value

    item_dict["updated_at"] = datetime.utcnow()
    _inventory_items[item_id] = InventoryItem(**item_dict)
    return _inventory_items[item_id]


@router.delete("/items/{item_id}", summary="Delete inventory item")
async def delete_inventory_item(item_id: str):
    """Delete an inventory item."""
    if item_id not in _inventory_items:
        raise HTTPException(status_code=404, detail="Inventory item not found")

    del _inventory_items[item_id]
    return {"status": "deleted", "id": item_id}


# =============================================================================
# Listing Draft Endpoints
# =============================================================================


def generate_listing_title(item: InventoryItem) -> str:
    """Generate a listing title from inventory item."""
    parts = [item.series_name, f"#{item.issue_number}"]

    if item.variant_description:
        parts.append(f"- {item.variant_description}")

    if item.is_slabbed and item.slab_grade:
        parts.append(f"CGC {item.slab_grade}")
    elif item.condition_profile:
        parts.append(item.condition_profile.grade_estimate)

    if item.publisher:
        parts.append(f"({item.publisher}")
        if item.publication_year:
            parts.append(f"{item.publication_year})")
        else:
            parts.append(")")

    return " ".join(parts)[:80]  # eBay title limit


def generate_listing_description(item: InventoryItem) -> str:
    """Generate a detailed listing description."""
    lines = []

    # Header
    lines.append(f"<h2>{item.series_name} #{item.issue_number}</h2>")

    if item.variant_description:
        lines.append(f"<p><strong>Variant:</strong> {item.variant_description}</p>")

    # Publisher/Year
    lines.append(f"<p><strong>Publisher:</strong> {item.publisher}")
    if item.publication_year:
        lines.append(f" ({item.publication_year})")
    lines.append("</p>")

    # Condition
    lines.append("<h3>Condition</h3>")
    if item.is_slabbed:
        lines.append(f"<p><strong>{item.slab_company} {item.slab_grade}</strong></p>")
        if item.slab_cert:
            lines.append(f"<p>Cert #: {item.slab_cert}</p>")
    elif item.condition_profile:
        cp = item.condition_profile
        lines.append(f"<p><strong>Grade Estimate:</strong> {cp.grade_estimate}</p>")
        lines.append(
            f"<p><strong>Condition:</strong> {cp.condition_category.value.replace('_', ' ').title()}</p>"
        )

        if cp.key_defects:
            lines.append("<p><strong>Noted Defects:</strong></p><ul>")
            for defect in cp.key_defects:
                lines.append(f"<li>{defect}</li>")
            lines.append("</ul>")

        if cp.pressing_recommended and cp.potential_grade:
            lines.append(
                f"<p><em>Pressing may improve grade to {cp.potential_grade}</em></p>"
            )

    # Shipping
    lines.append("<h3>Shipping</h3>")
    lines.append("<ul>")
    lines.append("<li>Shipped in Gemini mailer with cardboard backing</li>")
    lines.append("<li>Bagged and boarded for protection</li>")
    lines.append("<li>Tracking included</li>")
    lines.append("</ul>")

    # Footer
    lines.append("<hr>")
    lines.append("<p><em>Graded with GradeCast</em></p>")

    return "\n".join(lines)


@router.post("/drafts", response_model=ListingDraft, summary="Create listing draft")
async def create_listing_draft(request: CreateListingDraftRequest):
    """
    Generate a listing draft from an inventory item.

    Uses the item's data to create a channel-specific listing.
    """
    if request.inventory_item_id not in _inventory_items:
        raise HTTPException(status_code=404, detail="Inventory item not found")

    item = _inventory_items[request.inventory_item_id]

    # Generate title and description
    title = generate_listing_title(item)
    description = generate_listing_description(item)

    # A listing's price is the one somebody set: on the request, or on the item. None is made up
    # (this used to fall back to 25.00; alpha plan M2.8).
    if request.pricing is None and not item.estimated_value:
        raise HTTPException(status_code=422, detail="A listing needs a price. Set one on the draft or on the item.")
    pricing = request.pricing or ListingPricing(price=item.estimated_value, currency="USD")

    # Default shipping
    shipping = request.shipping or ListingShipping()

    draft_id = str(uuid.uuid4())
    draft = ListingDraft(
        id=draft_id,
        user_id=item.user_id,
        inventory_item_id=request.inventory_item_id,
        provider=request.provider,
        title=title,
        description=description,
        pricing=pricing,
        shipping=shipping,
        image_ids=[img.id for img in item.images],
        status=ListingStatus.draft,
    )

    _listing_drafts[draft_id] = draft
    return draft


@router.get("/drafts", response_model=List[ListingDraft], summary="List listing drafts")
async def list_listing_drafts(
    user_id: str = Query(..., description="User ID"),
    status: Optional[ListingStatus] = Query(None),
    provider: Optional[ListingChannel] = Query(None),
    limit: int = Query(50, le=100),
    offset: int = Query(0),
):
    """List listing drafts for a user."""
    drafts = [d for d in _listing_drafts.values() if d.user_id == user_id]

    if status:
        drafts = [d for d in drafts if d.status == status]

    if provider:
        drafts = [d for d in drafts if d.provider == provider]

    drafts.sort(key=lambda x: x.created_at, reverse=True)
    return drafts[offset : offset + limit]


@router.get(
    "/drafts/{draft_id}", response_model=ListingDraft, summary="Get listing draft"
)
async def get_listing_draft(draft_id: str):
    """Get a specific listing draft."""
    if draft_id not in _listing_drafts:
        raise HTTPException(status_code=404, detail="Listing draft not found")
    return _listing_drafts[draft_id]


@router.patch(
    "/drafts/{draft_id}", response_model=ListingDraft, summary="Update listing draft"
)
async def update_listing_draft(draft_id: str, request: UpdateListingDraftRequest):
    """Update a listing draft."""
    if draft_id not in _listing_drafts:
        raise HTTPException(status_code=404, detail="Listing draft not found")

    draft = _listing_drafts[draft_id]
    draft_dict = draft.dict()

    # Apply updates
    updates = request.dict(exclude_unset=True)
    for key, value in updates.items():
        if value is not None:
            draft_dict[key] = value

    draft_dict["updated_at"] = datetime.utcnow()
    _listing_drafts[draft_id] = ListingDraft(**draft_dict)
    return _listing_drafts[draft_id]


@router.post("/drafts/{draft_id}/publish", summary="Publish listing draft")
async def publish_listing_draft(draft_id: str):
    """
    Publish a listing draft to its channel.

    For eBay: Uses the Sell Inventory API to create items and offers.
    """
    from app.services.ebay_inventory_service import get_ebay_service, EbayEnvironment
    
    if draft_id not in _listing_drafts:
        raise HTTPException(status_code=404, detail="Listing draft not found")

    draft = _listing_drafts[draft_id]
    
    # Get the inventory item for additional details
    if draft.inventory_item_id not in _inventory_items:
        raise HTTPException(status_code=404, detail="Associated inventory item not found")
    
    item = _inventory_items[draft.inventory_item_id]
    
    # Handle eBay publishing
    if draft.provider == ListingChannel.ebay:
        try:
            ebay_service = get_ebay_service(EbayEnvironment.SANDBOX)
            
            if not ebay_service.is_configured:
                raise HTTPException(
                    status_code=503, 
                    detail="eBay credentials not configured"
                )
            
            # Get grade for condition mapping
            grade = 7.0  # Default
            if item.condition_profile and item.condition_profile.grade_estimate:
                try:
                    grade = float(item.condition_profile.grade_estimate)
                except ValueError:
                    pass
            
            # Get image URLs
            image_urls = [img.url for img in item.images if img.url]
            
            # Create listing on eBay
            result = await ebay_service.create_listing_from_collection_item(
                item_id=item.id,
                title=draft.title,
                description=draft.description,
                grade=grade,
                price=draft.pricing.price if draft.pricing else 25.0,
                user_id=item.user_id,
                image_urls=image_urls,
                publisher=item.publisher,
                issue_number=item.issue_number,
            )
            
            # Update draft with eBay info
            draft_dict = draft.dict()
            draft_dict['status'] = ListingStatus.ready  # Ready to publish offer
            draft_dict['provider_payload'] = result
            draft_dict['updated_at'] = datetime.utcnow()
            _listing_drafts[draft_id] = ListingDraft(**draft_dict)
            
            return {
                "status": "created",
                "sku": result["sku"],
                "offer_id": result.get("offer_id"),
                "message": "Inventory item created on eBay. Call /publish-offer to go live.",
            }
            
        except Exception as e:
            # Update draft with error
            draft_dict = draft.dict()
            draft_dict['status'] = ListingStatus.failed
            draft_dict['last_error'] = str(e)
            draft_dict['updated_at'] = datetime.utcnow()
            _listing_drafts[draft_id] = ListingDraft(**draft_dict)
            
            raise HTTPException(status_code=500, detail=f"eBay publish failed: {e}")
    
    # Fallback for non-eBay channels (demo mode)
    draft_dict = draft.dict()
    draft_dict["status"] = ListingStatus.published
    draft_dict["published_at"] = datetime.utcnow()
    draft_dict["published_listing_id"] = f"demo_{draft.provider.value}_{draft_id[:8]}"
    draft_dict["published_url"] = (
        f"https://example.com/listing/{draft_dict['published_listing_id']}"
    )
    draft_dict["updated_at"] = datetime.utcnow()

    _listing_drafts[draft_id] = ListingDraft(**draft_dict)

    # Update inventory item status
    if draft.inventory_item_id in _inventory_items:
        item = _inventory_items[draft.inventory_item_id]
        item_dict = item.dict()
        item_dict["status"] = "listed"
        item_dict["updated_at"] = datetime.utcnow()
        _inventory_items[draft.inventory_item_id] = InventoryItem(**item_dict)

    return {
        "status": "published",
        "listing_id": draft_dict["published_listing_id"],
        "url": draft_dict["published_url"],
    }


@router.post("/drafts/{draft_id}/publish-offer", summary="Publish eBay offer (go live)")
async def publish_ebay_offer(draft_id: str):
    """
    Publish an eBay offer to make the listing live.
    
    Call this after /publish creates the inventory item and offer.
    """
    from app.services.ebay_inventory_service import get_ebay_service, EbayEnvironment
    
    if draft_id not in _listing_drafts:
        raise HTTPException(status_code=404, detail="Listing draft not found")
    
    draft = _listing_drafts[draft_id]
    
    if draft.provider != ListingChannel.ebay:
        raise HTTPException(status_code=400, detail="This endpoint is for eBay listings only")
    
    # Get offer ID from provider payload
    offer_id = draft.provider_payload.get("offer_id") if draft.provider_payload else None
    if not offer_id:
        raise HTTPException(status_code=400, detail="No eBay offer ID found. Call /publish first.")
    
    try:
        ebay_service = get_ebay_service(EbayEnvironment.SANDBOX)
        
        # We need the user_id to get the correct token
        user_id = draft.user_id
        
        result = await ebay_service.publish_offer(offer_id, user_id=user_id)
        
        # Update draft
        draft_dict = draft.dict()
        draft_dict['status'] = ListingStatus.published
        draft_dict['published_at'] = datetime.utcnow()
        draft_dict['published_listing_id'] = result.get("listingId", offer_id)
        draft_dict['updated_at'] = datetime.utcnow()
        _listing_drafts[draft_id] = ListingDraft(**draft_dict)
        
        # Update inventory item
        if draft.inventory_item_id in _inventory_items:
            item = _inventory_items[draft.inventory_item_id]
            item_dict = item.dict()
            item_dict['status'] = 'listed'
            item_dict['updated_at'] = datetime.utcnow()
            _inventory_items[draft.inventory_item_id] = InventoryItem(**item_dict)
        
        return {
            "status": "live",
            "listing_id": draft_dict['published_listing_id'],
            "message": "Listing is now live on eBay!"
        }
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to publish offer: {e}")


# =============================================================================
# eBay OAuth Endpoints
# =============================================================================

@router.get("/ebay/auth-url", summary="Get eBay Authorization URL")
async def get_ebay_auth_url(user_id: str):
    """
    Get the URL to redirect the user to for eBay authorization.
    """
    from app.services.ebay_inventory_service import get_ebay_service, EbayEnvironment
    
    ebay_service = get_ebay_service(EbayEnvironment.SANDBOX)
    
    # We pass user_id as state so we know who authorized on callback
    url = ebay_service.get_consent_url(state=user_id)
    
    return {"url": url}


@router.get("/ebay/callback", summary="eBay OAuth Callback")
async def check_ebay_callback(code: str, state: str = None):
    """
    Callback for eBay OAuth. Exchanges code for user token.
    State parameter contains the user_id.
    """
    from app.services.ebay_inventory_service import get_ebay_service, EbayEnvironment
    
    if not code:
        raise HTTPException(status_code=400, detail="Missing auth code")
    
    if not state:
        raise HTTPException(status_code=400, detail="Missing state (user_id)")
    
    user_id = state
    ebay_service = get_ebay_service(EbayEnvironment.SANDBOX)
    
    try:
        token_data = await ebay_service.exchange_auth_code(code, user_id)
        
        # Determine redirect URL based on environment (Frontend URL)
        # For now return success HTML
        return {
            "status": "success", 
            "message": "eBay account connected successfully",
            "user_id": user_id,
            "expires_in": token_data["expires_in"]
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Auth failed: {str(e)}")


@router.get("/ebay/status", summary="Check eBay Connection Status")
async def check_ebay_status(user_id: str):
    """
    Check if the user has a valid eBay connection.
    """
    from app.services.ebay_inventory_service import get_ebay_service, EbayEnvironment
    
    ebay_service = get_ebay_service(EbayEnvironment.SANDBOX)
    token = ebay_service.get_user_token(user_id)
    
    return {
        "connected": bool(token),
        "user_id": user_id
    }


# =============================================================================
# CSV Export
# =============================================================================


@router.post("/export/csv", summary="Export inventory as CSV")
async def export_inventory_csv(request: CSVExportRequest):
    """
    Export selected inventory items as CSV.

    Supports multiple formats: generic, shopify, ebay.
    """
    rows = []

    for item_id in request.inventory_item_ids:
        if item_id not in _inventory_items:
            continue

        item = _inventory_items[item_id]

        # Get image URLs
        image_urls = [img.url for img in item.images if img.url]

        # Build condition string
        condition = ""
        if item.is_slabbed:
            condition = f"{item.slab_company} {item.slab_grade}"
        elif item.condition_profile:
            condition = item.condition_profile.grade_estimate

        row = CSVExportRow(
            title=generate_listing_title(item),
            description=generate_listing_description(item),
            price=item.estimated_value or 0,
            quantity=1,
            sku=item.id[:8],
            series_name=item.series_name,
            issue_number=item.issue_number,
            publisher=item.publisher,
            year=item.publication_year,
            condition=condition,
            variant=item.variant_description,
            category="Comics",
            tags=",".join(item.variant_flags) if item.variant_flags else None,
            image_1=image_urls[0] if len(image_urls) > 0 else None,
            image_2=image_urls[1] if len(image_urls) > 1 else None,
            image_3=image_urls[2] if len(image_urls) > 2 else None,
            image_4=image_urls[3] if len(image_urls) > 3 else None,
            weight_oz=8.0,
            internal_id=item.id,
        )
        rows.append(row.dict())

    # Format-specific column ordering
    if request.format == "shopify":
        columns = [
            "title",
            "description",
            "sku",
            "price",
            "quantity",
            "category",
            "tags",
            "image_1",
            "image_2",
            "image_3",
            "image_4",
            "weight_oz",
            "variant",
        ]
    elif request.format == "ebay":
        columns = [
            "title",
            "description",
            "price",
            "quantity",
            "condition",
            "category",
            "image_1",
            "image_2",
            "image_3",
            "image_4",
        ]
    else:
        columns = list(CSVExportRow.__fields__.keys())

    return {
        "format": request.format,
        "columns": columns,
        "rows": rows,
        "count": len(rows),
    }


# =============================================================================
# Templates
# =============================================================================


@router.post(
    "/templates", response_model=ListingTemplate, summary="Create listing template"
)
async def create_listing_template(template: ListingTemplate):
    """Create a reusable listing template."""
    template_id = str(uuid.uuid4())
    template_dict = template.dict()
    template_dict["id"] = template_id
    template_dict["created_at"] = datetime.utcnow()

    _listing_templates[template_id] = ListingTemplate(**template_dict)
    return _listing_templates[template_id]


@router.get(
    "/templates", response_model=List[ListingTemplate], summary="List templates"
)
async def list_listing_templates(user_id: str = Query(...)):
    """List listing templates for a user."""
    return [t for t in _listing_templates.values() if t.user_id == user_id]


@router.delete("/templates/{template_id}", summary="Delete template")
async def delete_listing_template(template_id: str):
    """Delete a listing template."""
    if template_id in _listing_templates:
        del _listing_templates[template_id]
    return {"status": "deleted"}
