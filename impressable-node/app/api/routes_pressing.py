"""
Pressing Service Directory API routes.

Provides endpoints for listing and filtering vetted pressing services.
Phase 2.5: Trust + lead routing only (not a marketplace).
"""

from enum import Enum
from typing import List, Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel

router = APIRouter(prefix="/pressing", tags=["Pressing"])


class ReputationLevel(str, Enum):
    excellent = "excellent"
    good = "good"
    new = "new"


class PressingServiceType(str, Enum):
    standard_dry_press = "standard_dry_press"
    cleaning = "cleaning"
    tear_seal = "tear_seal"
    spine_roll_correction = "spine_roll_correction"
    color_touch = "color_touch"
    full_restoration = "full_restoration"


class PricingInfo(BaseModel):
    standard: float
    rush: Optional[float] = None
    cleaning: Optional[float] = None
    notes: Optional[str] = None


class TurnaroundRange(BaseModel):
    min: int
    max: int


class TurnaroundInfo(BaseModel):
    standard: TurnaroundRange
    rush: Optional[TurnaroundRange] = None


class ContactInfo(BaseModel):
    email: Optional[str] = None
    phone: Optional[str] = None
    instagram: Optional[str] = None
    facebook: Optional[str] = None


class LocationInfo(BaseModel):
    city: str
    state: str
    country: str


class PressingService(BaseModel):
    id: str
    name: str
    website: str
    description: str
    pricing: PricingInfo
    turnaround: TurnaroundInfo
    services: List[PressingServiceType]
    accepts_raw: bool
    accepts_slab_crack: bool
    ships_international: bool
    vetted: bool
    vetted_date: Optional[str] = None
    reputation: ReputationLevel
    years_in_business: Optional[int] = None
    contact: ContactInfo
    location: LocationInfo
    specialties: Optional[List[str]] = None
    warnings: Optional[List[str]] = None


# Pressing services data (would normally come from database)
PRESSING_SERVICES: List[dict] = [
    {
        "id": "ccs-cgc",
        "name": "CCS (CGC Pressing)",
        "website": "https://www.cgccomics.com/submit/services-fees/ccs/",
        "description": "Official pressing service from CGC. Industry standard with direct submission pipeline to grading.",
        "pricing": {
            "standard": 25,
            "rush": 40,
            "notes": "Pricing varies by tier and comic value",
        },
        "turnaround": {
            "standard": {"min": 40, "max": 65},
            "rush": {"min": 15, "max": 25},
        },
        "services": ["standard_dry_press", "cleaning"],
        "accepts_raw": True,
        "accepts_slab_crack": False,
        "ships_international": True,
        "vetted": True,
        "vetted_date": "2025-01-01",
        "reputation": "excellent",
        "years_in_business": 20,
        "contact": {"email": "support@cgccomics.com"},
        "location": {"city": "Sarasota", "state": "FL", "country": "USA"},
        "specialties": ["High-value keys", "Modern Age", "Direct CGC submission"],
    },
    {
        "id": "hero-restoration",
        "name": "Hero Restoration",
        "website": "https://www.herorestoration.com",
        "description": "Premium pressing and restoration services. Known for quality work on Golden Age books.",
        "pricing": {
            "standard": 20,
            "rush": 35,
            "cleaning": 10,
            "notes": "Volume discounts for 10+ books",
        },
        "turnaround": {
            "standard": {"min": 20, "max": 35},
            "rush": {"min": 7, "max": 14},
        },
        "services": [
            "standard_dry_press",
            "cleaning",
            "tear_seal",
            "spine_roll_correction",
        ],
        "accepts_raw": True,
        "accepts_slab_crack": True,
        "ships_international": True,
        "vetted": True,
        "vetted_date": "2025-01-01",
        "reputation": "excellent",
        "years_in_business": 15,
        "contact": {
            "email": "info@herorestoration.com",
            "instagram": "@herorestoration",
        },
        "location": {"city": "Chicago", "state": "IL", "country": "USA"},
        "specialties": ["Golden Age", "Silver Age", "Spine roll correction"],
    },
    {
        "id": "pressing-matters",
        "name": "Pressing Matters",
        "website": "https://www.pressingmatters.com",
        "description": "Fast turnaround pressing service popular with flippers and dealers.",
        "pricing": {
            "standard": 15,
            "rush": 25,
            "notes": "Flat rate pricing, no value tiers",
        },
        "turnaround": {
            "standard": {"min": 10, "max": 20},
            "rush": {"min": 3, "max": 7},
        },
        "services": ["standard_dry_press", "cleaning"],
        "accepts_raw": True,
        "accepts_slab_crack": False,
        "ships_international": False,
        "vetted": True,
        "vetted_date": "2025-01-01",
        "reputation": "good",
        "years_in_business": 8,
        "contact": {
            "email": "press@pressingmatters.com",
            "facebook": "PressingMattersComics",
        },
        "location": {"city": "Dallas", "state": "TX", "country": "USA"},
        "specialties": ["Fast turnaround", "Modern Age", "Volume pressing"],
    },
    {
        "id": "maximum-pressing",
        "name": "Maximum Pressing",
        "website": "https://www.maximumpressing.com",
        "description": "Budget-friendly pressing with consistent quality. Great for mid-range books.",
        "pricing": {"standard": 12, "rush": 20, "cleaning": 5},
        "turnaround": {
            "standard": {"min": 15, "max": 30},
            "rush": {"min": 5, "max": 10},
        },
        "services": ["standard_dry_press", "cleaning"],
        "accepts_raw": True,
        "accepts_slab_crack": False,
        "ships_international": False,
        "vetted": True,
        "vetted_date": "2025-01-01",
        "reputation": "good",
        "years_in_business": 5,
        "contact": {"instagram": "@maximumpressing"},
        "location": {"city": "Phoenix", "state": "AZ", "country": "USA"},
        "specialties": ["Budget pressing", "Modern Age", "Copper Age"],
    },
    {
        "id": "comic-surgery",
        "name": "Comic Book Surgery",
        "website": "https://www.comicbooksurgery.com",
        "description": "Full-service restoration shop. Handles everything from pressing to color touch.",
        "pricing": {
            "standard": 30,
            "rush": 50,
            "cleaning": 15,
            "notes": "Restoration services priced separately",
        },
        "turnaround": {
            "standard": {"min": 30, "max": 60},
            "rush": {"min": 10, "max": 20},
        },
        "services": [
            "standard_dry_press",
            "cleaning",
            "tear_seal",
            "spine_roll_correction",
            "color_touch",
            "full_restoration",
        ],
        "accepts_raw": True,
        "accepts_slab_crack": True,
        "ships_international": True,
        "vetted": True,
        "vetted_date": "2025-01-01",
        "reputation": "excellent",
        "years_in_business": 12,
        "contact": {"email": "surgery@comicbooksurgery.com", "phone": "555-COMIC"},
        "location": {"city": "Los Angeles", "state": "CA", "country": "USA"},
        "specialties": [
            "Full restoration",
            "Golden Age",
            "High-value keys",
            "Color touch",
        ],
        "warnings": ["Restoration affects label color (purple)"],
    },
    {
        "id": "elite-pressing",
        "name": "Elite Comic Pressing",
        "website": "https://www.elitecomicpressing.com",
        "description": "Mid-tier pressing service with good communication and tracking.",
        "pricing": {"standard": 18, "cleaning": 8},
        "turnaround": {"standard": {"min": 20, "max": 40}},
        "services": ["standard_dry_press", "cleaning"],
        "accepts_raw": True,
        "accepts_slab_crack": False,
        "ships_international": False,
        "vetted": True,
        "vetted_date": "2025-01-01",
        "reputation": "good",
        "years_in_business": 6,
        "contact": {"email": "info@elitecomicpressing.com"},
        "location": {"city": "Atlanta", "state": "GA", "country": "USA"},
        "specialties": ["Bronze Age", "Copper Age"],
    },
    {
        "id": "uk-comic-pressing",
        "name": "UK Comic Pressing",
        "website": "https://www.ukcomicpressing.co.uk",
        "description": "Leading pressing service in the UK. Saves international shipping for European collectors.",
        "pricing": {
            "standard": 22,
            "rush": 35,
            "cleaning": 10,
            "notes": "Prices in GBP, converted for display",
        },
        "turnaround": {
            "standard": {"min": 15, "max": 30},
            "rush": {"min": 5, "max": 10},
        },
        "services": ["standard_dry_press", "cleaning", "spine_roll_correction"],
        "accepts_raw": True,
        "accepts_slab_crack": True,
        "ships_international": True,
        "vetted": True,
        "vetted_date": "2025-01-01",
        "reputation": "good",
        "years_in_business": 7,
        "contact": {
            "email": "press@ukcomicpressing.co.uk",
            "instagram": "@ukcomicpressing",
        },
        "location": {"city": "London", "state": "", "country": "UK"},
        "specialties": ["UK/European shipping", "Marvel UK variants"],
    },
]


@router.get(
    "/services", response_model=List[PressingService], summary="List pressing services"
)
async def list_pressing_services(
    sort_by: str = Query("price", description="Sort by: price, turnaround, reputation"),
    max_price: Optional[float] = Query(None, description="Maximum standard price"),
    max_turnaround: Optional[int] = Query(None, description="Maximum turnaround days"),
    requires_rush: Optional[bool] = Query(None, description="Requires rush service"),
    accepts_slab_crack: Optional[bool] = Query(
        None, description="Must accept slab crack"
    ),
    ships_international: Optional[bool] = Query(
        None, description="Must ship international"
    ),
    vetted_only: bool = Query(True, description="Only vetted services"),
):
    """
    List all pressing services with optional filtering and sorting.

    Returns vetted pressing services for trust + lead routing.
    """
    services = PRESSING_SERVICES.copy()

    # Apply filters
    if vetted_only:
        services = [s for s in services if s.get("vetted", False)]

    if max_price is not None:
        services = [s for s in services if s["pricing"]["standard"] <= max_price]

    if max_turnaround is not None:
        services = [
            s for s in services if s["turnaround"]["standard"]["max"] <= max_turnaround
        ]

    if requires_rush:
        services = [s for s in services if s["turnaround"].get("rush") is not None]

    if accepts_slab_crack:
        services = [s for s in services if s.get("accepts_slab_crack", False)]

    if ships_international:
        services = [s for s in services if s.get("ships_international", False)]

    # Apply sorting
    if sort_by == "price":
        services.sort(key=lambda s: s["pricing"]["standard"])
    elif sort_by == "turnaround":
        services.sort(key=lambda s: s["turnaround"]["standard"]["min"])
    elif sort_by == "reputation":
        rep_order = {"excellent": 0, "good": 1, "new": 2}
        services.sort(key=lambda s: rep_order.get(s.get("reputation", "new"), 2))

    return services


@router.get(
    "/services/{service_id}",
    response_model=PressingService,
    summary="Get pressing service by ID",
)
async def get_pressing_service(service_id: str):
    """
    Get details for a specific pressing service.
    """
    for service in PRESSING_SERVICES:
        if service["id"] == service_id:
            return service

    from fastapi import HTTPException

    raise HTTPException(
        status_code=404, detail=f"Pressing service '{service_id}' not found"
    )


@router.get("/recommendations", summary="Get pressing recommendations for a comic")
async def get_pressing_recommendations(
    current_grade: str = Query(..., description="Current grade (e.g., '7.0')"),
    potential_grade: str = Query(
        ..., description="Potential grade after pressing (e.g., '8.5')"
    ),
    current_value: float = Query(..., description="Current estimated value"),
    location: Optional[str] = Query(None, description="User's country for shipping"),
):
    """
    Get personalized pressing service recommendations based on comic value and ROI.

    This is a Pro feature that helps users decide:
    1. Whether pressing is worth it
    2. Which service offers the best value
    """
    # Calculate expected value increase
    try:
        current = float(current_grade)
        potential = float(potential_grade)
        grade_increase = potential - current
    except ValueError:
        grade_increase = 0

    # Estimate potential value increase (simplified)
    # In reality, this would use actual market data
    value_increase_pct = min(
        grade_increase * 0.15, 0.5
    )  # ~15% per grade point, max 50%
    potential_value = current_value * (1 + value_increase_pct)

    # Get services and calculate ROI for each
    recommendations = []
    for service in PRESSING_SERVICES:
        if not service.get("vetted"):
            continue

        press_cost = service["pricing"]["standard"]
        cleaning_cost = service["pricing"].get("cleaning", 0)
        total_cost = press_cost + cleaning_cost

        # Calculate net profit
        net_profit = (potential_value - current_value) - total_cost
        roi_percentage = (net_profit / total_cost) * 100 if total_cost > 0 else 0

        # Check if international shipping matters
        if (
            location
            and location.upper() != "USA"
            and not service.get("ships_international")
        ):
            continue

        recommendations.append(
            {
                "service_id": service["id"],
                "service_name": service["name"],
                "pressing_cost": press_cost,
                "total_cost": total_cost,
                "expected_value_increase": potential_value - current_value,
                "net_profit": net_profit,
                "roi_percentage": round(roi_percentage, 1),
                "turnaround_days": f"{service['turnaround']['standard']['min']}-{service['turnaround']['standard']['max']}",
                "reputation": service.get("reputation", "new"),
                "recommended": net_profit > 10
                and roi_percentage > 50,  # Worth it if >$10 profit and >50% ROI
            }
        )

    # Sort by ROI
    recommendations.sort(key=lambda r: r["roi_percentage"], reverse=True)

    # Overall recommendation
    worth_pressing = any(r["recommended"] for r in recommendations)
    best_value = recommendations[0] if recommendations else None

    return {
        "current_grade": current_grade,
        "potential_grade": potential_grade,
        "current_value": current_value,
        "potential_value": round(potential_value, 2),
        "expected_increase": round(potential_value - current_value, 2),
        "worth_pressing": worth_pressing,
        "best_value_service": best_value["service_name"] if best_value else None,
        "recommendations": recommendations[:5],  # Top 5
    }
