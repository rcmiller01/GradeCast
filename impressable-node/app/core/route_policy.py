"""Strict-mode route policy: who may call which route.

In beta and production (``auth_policy.auth_strict_enabled``) every route is one of

  public    no sign-in; a short reviewed list
  service   checks its own secret and must fail closed without it
  user      any signed-in account; the route scopes records to that account
  operator  everything else: only accounts in OPERATOR_USER_IDS or DEALER_USER_IDS,
            and "Not found" for every other signed-in account

A route nobody classified is operator-only, so a new route is closed until someone decides it is
part of the product. Outside strict mode the gate does nothing; development keeps its fallbacks.

Dealers count as operators for now because the only dealer account is the owner's. Split the two
before a dealer tier is offered to anyone else.

The gate is an app-level dependency, not a middleware, so its 401 passes back through the CORS
middleware and the browser can read it.
"""
import os
from typing import Optional

from fastapi import HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials

from app.core.auth_policy import auth_required, auth_strict_enabled

PUBLIC_ROUTES = frozenset({
    ("GET", "/health"),
    ("GET", "/health/readiness"),
    ("GET", "/api/auth/status"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/register"),
    ("POST", "/api/auth/refresh"),
    ("POST", "/api/auth/logout"),
    # The emailed links of a person who is not signed in: confirm an address, reset a password.
    ("POST", "/api/auth/verify-email"),
    ("POST", "/api/auth/resend-verification"),
    ("POST", "/api/auth/password-reset/request"),
    ("POST", "/api/auth/password-reset/confirm"),
    # The Terms of Use and the Privacy Notice, read before signing up.
    ("GET", "/api/auth/legal"),
    ("GET", "/api/auth/legal/{name}"),
    # Sign in with Google and Apple, and the browser hand-off for the phones (M5b): each checks a
    # provider token or a one-time code itself.
    ("POST", "/api/auth/provider/{provider}"),
    ("POST", "/api/auth/provider/{provider}/handoff"),
    ("POST", "/api/auth/provider/redeem"),
    # Served configuration the apps read before sign-in; no account data.
    ("GET", "/grading-pipeline/slot-plans"),
    ("GET", "/grading-pipeline/slot-plans/{name}"),
    ("GET", "/grading-pipeline/guide-strings"),
    ("GET", "/grading-pipeline/grade-scale"),
    ("GET", "/quality/thresholds"),
})
# Replica sync checks CAPTURE_SYNC_TOKEN; the Stripe webhook checks Stripe's signature.
SERVICE_PREFIXES = ("/capture-sync",)
SERVICE_ROUTES = frozenset({("POST", "/subscription/webhook")})
# The product surface for an ordinary account. Every route under these scopes by the caller.
USER_PREFIXES = ("/api/auth", "/api/collection", "/capture-submissions", "/account-settings")
# /api/export is not a user prefix: only these two were rebuilt on the caller's own collection (alpha
# M2.4). Its summary and import routes still read the legacy shared store and stay operator-only.
USER_ROUTES = frozenset({("GET", "/api/export/csv"), ("GET", "/api/export/json")})


def classify(method: str, path: str) -> str:
    """Policy class for a route template such as ``/capture-submissions/{submission_id}``."""
    key = (method.upper(), path)
    if key in PUBLIC_ROUTES:
        return "public"
    if key in SERVICE_ROUTES or any(_under(path, prefix) for prefix in SERVICE_PREFIXES):
        return "service"
    if key in USER_ROUTES or any(_under(path, prefix) for prefix in USER_PREFIXES):
        return "user"
    return "operator"


def _under(path: str, prefix: str) -> bool:
    base = prefix.rstrip("/")
    return path == base or path.startswith(base + "/")


def operator_ids() -> set:
    return {item.strip() for name in ("OPERATOR_USER_IDS", "DEALER_USER_IDS")
            for item in os.getenv(name, "").split(",") if item.strip()}


def _identity(request: Request) -> Optional[dict]:
    scheme, _, token = (request.headers.get("Authorization") or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    from app.core.auth import get_current_user_optional

    try:
        return get_current_user_optional(HTTPAuthorizationCredentials(scheme="Bearer", credentials=token.strip()))
    except Exception:  # an unreachable or unconfigured provider is not a signed-in user
        return None


async def strict_route_gate(request: Request) -> None:
    if not auth_strict_enabled():
        return
    route = request.scope.get("route")
    policy = classify(request.method, getattr(route, "path", request.url.path))
    if policy in ("public", "service"):
        return
    user = _identity(request)
    if not user or not user.get("user_id"):
        raise auth_required("Missing or invalid authentication token")
    if policy == "operator" and user["user_id"] not in operator_ids():
        raise HTTPException(status_code=404, detail="Not found")
