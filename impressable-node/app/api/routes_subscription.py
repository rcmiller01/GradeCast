"""
Subscription/Billing API routes.

Handles Stripe integration for Pro tier subscriptions.
Phase 2.5: Revenue Foundation - $9.99/mo Pro tier
"""

import hashlib
import hmac
import logging
import os
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel

router = APIRouter(prefix="/subscription", tags=["Subscription"])

_logger = logging.getLogger(__name__)

# Stripe configuration (from environment)
STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY", "")
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "")
STRIPE_PRICE_ID_PRO = os.getenv(
    "STRIPE_PRICE_ID_PRO", "price_pro_monthly"
)  # Replace with actual Stripe price ID

# ---------------------------------------------------------------------------
# Production Stripe mode guard
# Runs at import time so configuration errors surface on startup, not at
# first checkout attempt.
# ---------------------------------------------------------------------------
_STRIPE_ENV = os.getenv("STRIPE_ENV", "test")  # 'test' or 'production'
if _STRIPE_ENV == "production":
    if not STRIPE_SECRET_KEY:
        _logger.error(
            "[Stripe] STRIPE_ENV=production but STRIPE_SECRET_KEY is not set! "
            "Checkout will fail."
        )
    elif STRIPE_SECRET_KEY.startswith("sk_test_"):
        _logger.error(
            "[Stripe] STRIPE_ENV=production but STRIPE_SECRET_KEY is a test key "
            "(sk_test_*). Set a live key (sk_live_*) before processing real payments."
        )
    else:
        if not STRIPE_WEBHOOK_SECRET:
            _logger.warning(
                "[Stripe] STRIPE_ENV=production but STRIPE_WEBHOOK_SECRET is not set "
                "\u2014 webhook signature verification will be skipped."
            )
        if not STRIPE_PRICE_ID_PRO.startswith("price_"):
            _logger.warning(
                "[Stripe] STRIPE_PRICE_ID_PRO=%r looks invalid "
                "\u2014 expected a Stripe price ID starting with 'price_'.",
                STRIPE_PRICE_ID_PRO,
            )
        else:
            _logger.info("[Stripe] \u2713 Production Stripe configuration verified")

# Pro tier features
PRO_FEATURES = [
    "Live market data (eBay sold prices)",
    "Personalized pressing recommendations",
    "ROI calculator with real prices",
    "Quick listing tool with templates",
    "Collection cloud sync",
    "Priority support",
    "Early access to new features",
]


class SubscriptionStatus(BaseModel):
    is_pro: bool
    subscription_id: Optional[str] = None
    status: str  # 'active', 'canceled', 'past_due', 'trialing', 'none'
    current_period_end: Optional[int] = None
    cancel_at_period_end: bool = False


class CreateCheckoutRequest(BaseModel):
    user_id: str
    success_url: str
    cancel_url: str


class CreateCheckoutResponse(BaseModel):
    checkout_url: str
    session_id: str


class CustomerPortalRequest(BaseModel):
    user_id: str
    return_url: str


class CustomerPortalResponse(BaseModel):
    portal_url: str


# In-memory subscription store (would be database in production)
# Maps user_id -> subscription data
_subscriptions: dict = {}


@router.get(
    "/status/{user_id}",
    response_model=SubscriptionStatus,
    summary="Get subscription status",
)
async def get_subscription_status(user_id: str):
    """
    Get the subscription status for a user.

    Returns whether the user has Pro access and subscription details.
    """
    # Check our local store first
    if user_id in _subscriptions:
        sub = _subscriptions[user_id]
        return SubscriptionStatus(
            is_pro=sub.get("status") == "active",
            subscription_id=sub.get("subscription_id"),
            status=sub.get("status", "none"),
            current_period_end=sub.get("current_period_end"),
            cancel_at_period_end=sub.get("cancel_at_period_end", False),
        )

    # No subscription found
    return SubscriptionStatus(is_pro=False, status="none")


@router.get("/features", summary="Get Pro tier features")
async def get_pro_features():
    """
    Get the list of features included in the Pro tier.
    """
    return {
        "tier": "Pro",
        "price": 9.99,
        "currency": "USD",
        "interval": "month",
        "features": PRO_FEATURES,
        "trial_days": 7,  # 7-day free trial
    }


@router.post(
    "/create-checkout",
    response_model=CreateCheckoutResponse,
    summary="Create Stripe checkout session",
)
async def create_checkout_session(request: CreateCheckoutRequest):
    """
    Create a Stripe Checkout session for Pro subscription.

    Returns a URL to redirect the user to Stripe's hosted checkout page.
    """
    if not STRIPE_SECRET_KEY:
        # Demo mode - return mock checkout
        return CreateCheckoutResponse(
            checkout_url=f"{request.success_url}?demo=true&user_id={request.user_id}",
            session_id="demo_session_" + request.user_id,
        )

    try:
        import stripe

        stripe.api_key = STRIPE_SECRET_KEY

        # Create checkout session
        session = stripe.checkout.Session.create(
            mode="subscription",
            payment_method_types=["card"],
            line_items=[
                {
                    "price": STRIPE_PRICE_ID_PRO,
                    "quantity": 1,
                }
            ],
            success_url=request.success_url + "?session_id={CHECKOUT_SESSION_ID}",
            cancel_url=request.cancel_url,
            client_reference_id=request.user_id,
            subscription_data={
                "trial_period_days": 7,  # 7-day free trial
                "metadata": {
                    "user_id": request.user_id,
                },
            },
            metadata={
                "user_id": request.user_id,
            },
        )

        return CreateCheckoutResponse(checkout_url=session.url, session_id=session.id)

    except ImportError:
        # Stripe not installed - return demo
        return CreateCheckoutResponse(
            checkout_url=f"{request.success_url}?demo=true",
            session_id="demo_session_no_stripe",
        )
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to create checkout: {str(e)}"
        )


@router.post(
    "/customer-portal",
    response_model=CustomerPortalResponse,
    summary="Create customer portal session",
)
async def create_customer_portal(request: CustomerPortalRequest):
    """
    Create a Stripe Customer Portal session for managing subscription.

    Allows users to update payment method, cancel subscription, etc.
    """
    if not STRIPE_SECRET_KEY:
        return CustomerPortalResponse(portal_url=f"{request.return_url}?demo=true")

    try:
        import stripe

        stripe.api_key = STRIPE_SECRET_KEY

        # Get customer ID from subscription
        sub = _subscriptions.get(request.user_id, {})
        customer_id = sub.get("customer_id")

        if not customer_id:
            raise HTTPException(status_code=404, detail="No subscription found")

        session = stripe.billing_portal.Session.create(
            customer=customer_id,
            return_url=request.return_url,
        )

        return CustomerPortalResponse(portal_url=session.url)

    except ImportError:
        return CustomerPortalResponse(portal_url=f"{request.return_url}?demo=true")
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to create portal: {str(e)}"
        )


@router.post("/webhook", summary="Stripe webhook handler")
async def handle_stripe_webhook(
    request: Request,
    stripe_signature: Optional[str] = Header(None, alias="Stripe-Signature"),
):
    """
    Handle Stripe webhook events for subscription updates.

    This endpoint receives events from Stripe and updates subscription status.
    """
    if not STRIPE_SECRET_KEY or not STRIPE_WEBHOOK_SECRET:
        # Demo mode - just return success
        return {"status": "demo_mode"}

    try:
        import stripe

        stripe.api_key = STRIPE_SECRET_KEY

        payload = await request.body()

        # Verify webhook signature
        try:
            event = stripe.Webhook.construct_event(
                payload, stripe_signature, STRIPE_WEBHOOK_SECRET
            )
        except stripe.error.SignatureVerificationError:
            raise HTTPException(status_code=400, detail="Invalid signature")

        # Handle different event types
        event_type = event["type"]
        data = event["data"]["object"]

        if event_type == "checkout.session.completed":
            # New subscription created
            user_id = data.get("client_reference_id") or data.get("metadata", {}).get(
                "user_id"
            )
            if user_id:
                _subscriptions[user_id] = {
                    "subscription_id": data.get("subscription"),
                    "customer_id": data.get("customer"),
                    "status": "active",
                }

        elif event_type == "customer.subscription.updated":
            # Subscription status changed
            user_id = data.get("metadata", {}).get("user_id")
            if user_id and user_id in _subscriptions:
                _subscriptions[user_id].update(
                    {
                        "status": data.get("status"),
                        "current_period_end": data.get("current_period_end"),
                        "cancel_at_period_end": data.get("cancel_at_period_end", False),
                    }
                )

        elif event_type == "customer.subscription.deleted":
            # Subscription canceled
            user_id = data.get("metadata", {}).get("user_id")
            if user_id and user_id in _subscriptions:
                _subscriptions[user_id]["status"] = "canceled"

        elif event_type == "invoice.payment_failed":
            # Payment failed
            user_id = (
                data.get("subscription_details", {}).get("metadata", {}).get("user_id")
            )
            if user_id and user_id in _subscriptions:
                _subscriptions[user_id]["status"] = "past_due"

        return {"status": "success", "event_type": event_type}

    except ImportError:
        return {"status": "stripe_not_installed"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Webhook error: {str(e)}")


@router.post("/demo/activate/{user_id}", summary="Activate demo Pro subscription")
async def activate_demo_subscription(user_id: str):
    """
    Activate a demo Pro subscription for testing.

    This is for development/demo purposes only.
    In production, subscriptions are activated via Stripe webhooks.
    """
    import time

    _subscriptions[user_id] = {
        "subscription_id": f"demo_sub_{user_id}",
        "customer_id": f"demo_cus_{user_id}",
        "status": "active",
        "current_period_end": int(time.time())
        + (30 * 24 * 60 * 60),  # 30 days from now
        "cancel_at_period_end": False,
    }

    return {
        "status": "activated",
        "message": "Demo Pro subscription activated for 30 days",
        "subscription": _subscriptions[user_id],
    }


@router.post("/demo/deactivate/{user_id}", summary="Deactivate demo Pro subscription")
async def deactivate_demo_subscription(user_id: str):
    """
    Deactivate a demo Pro subscription.
    """
    if user_id in _subscriptions:
        del _subscriptions[user_id]

    return {"status": "deactivated"}
