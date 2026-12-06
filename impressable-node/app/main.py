import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

# Load impressable-node/.env before any os.getenv reads. Pydantic settings load
# this file for typed config, but database startup also reads directly from env.
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

# Configure logging to stdout so CloudWatch captures all log messages
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    stream=sys.stdout,
    force=True,
)

from app.api import routes_prices  # POST /prices/update
from app.api import (
    auth,
    collection,
    comic_identification,
    export,
    routes_admin_accounts,
    routes_admin_metrics,
    routes_analyze,
    routes_annotations,
    routes_api_keys,
    routes_api_v1,
    routes_audit,
    routes_coco_annotations,
    routes_capture,
    routes_capture_sync,
    routes_community,
    routes_config,
    routes_grade,
    routes_grading,
    routes_grading_pipeline,
    routes_health,
    routes_inventory,
    routes_market_data,
    routes_model,
    routes_physical_defects,
    routes_human_link_truth,
    routes_grade_scale,
    routes_slot_plans,
    routes_comic_id,
    routes_premium_grading,
    routes_premium_jobs,
    routes_pressing,
    routes_pricing,
    routes_public,
    routes_quality,
    routes_subscription,
    routes_wantlist,
)
from app.config import Settings
from app.core.auth_policy import (
    assert_auth_configured_for_profile,
    auth_strict_enabled,
    dev_auth_fallbacks_allowed,
)

# Initialize database on startup
from app.core.database import init_db
from app.core.limiter import limiter

settings = Settings()

app = FastAPI(
    title="GradeCast Local Grading Node",
    version="0.1.0",
    redirect_slashes=False,  # Prevent 307 redirects that strip CORS headers
)


# Startup event - initialize database and background scheduler
@app.on_event("startup")
async def startup_event():
    """Initialize database connection and background scheduler on startup."""
    assert_auth_configured_for_profile()
    _auth_profile = "strict" if auth_strict_enabled() else "development"
    _dev_fallbacks = "enabled" if dev_auth_fallbacks_allowed() else "disabled"
    print(f"[Auth] profile={_auth_profile}, dev_fallbacks={_dev_fallbacks}")

    # wo20260822G re-audit fix: validate served config at boot, not lazily on
    # first mobile request. A broken slot plan or guide catalog must fail the
    # process, not the first capture screen. Boot validators raise eagerly;
    # request-path reloads stay queryable-safe.
    from app.core.slot_plans import validate_boot_slot_plans
    from app.core.guide_strings import validate_boot_guide_strings

    validate_boot_slot_plans()
    validate_boot_guide_strings()
    from app.core.grade_scale import validate_boot_grade_scale

    validate_boot_grade_scale()
    print("[Config] slot plans + guide catalog validated")

    # wo20260822H re-audit fix: unsafe flag composition fails fast. Auto-
    # switching a session to slab_v1 without the label-bypass gate would run
    # defect inference on images shot through plastic.
    from app.services.premium_pipeline import (
        slab_auto_switch_enabled,
        slab_label_grade_bypass_enabled,
    )

    if slab_auto_switch_enabled() and not slab_label_grade_bypass_enabled():
        raise RuntimeError(
            "Unsafe slab configuration: SLAB_AUTO_SWITCH is enabled but "
            "SLAB_LABEL_GRADE_BYPASS_ENABLED is off. Auto-switched sessions "
            "would reach defect inference on slabbed books. Either enable "
            "SLAB_LABEL_GRADE_BYPASS_ENABLED=1 or set SLAB_AUTO_SWITCH=0."
        )

    # Database initialization
    database_url = os.getenv("DATABASE_URL")
    if database_url:
        print(f"[DB] Initializing PostgreSQL connection...")
        try:
            init_db(database_url)
            print(f"[DB] ✓ Connected to PostgreSQL")

            # Run pending Alembic migrations
            try:
                from alembic import command
                from alembic.config import Config

                alembic_cfg = Config("alembic.ini")
                alembic_cfg.set_main_option("sqlalchemy.url", database_url)
                command.upgrade(alembic_cfg, "head")
                print("[DB] ✓ Alembic migrations applied")
            except Exception as mig_err:
                print(f"[DB] ⚠ Alembic migration failed: {mig_err}")
                print("[DB]   Tables may need manual migration or 'alembic stamp head'")

        except Exception as e:
            print(f"[DB] ⚠ Failed to connect to PostgreSQL: {e}")
            print(f"[DB] Falling back to JSON file storage")
    else:
        print("[DB] No DATABASE_URL found - using JSON file storage")

    # Wantlist background scheduler initialization
    # Only start if explicitly enabled via environment variable
    if os.getenv("ENABLE_WANTLIST_SCHEDULER", "false").lower() == "true":
        print("[SCHEDULER] Starting wantlist background polling...")
        try:
            from app.services.wantlist_scheduler import start_scheduler

            await start_scheduler()
            print("[SCHEDULER] ✓ Background polling started")
        except Exception as e:
            print(f"[SCHEDULER] ⚠ Failed to start scheduler: {e}")
    else:
        print(
            "[SCHEDULER] Background polling disabled (set ENABLE_WANTLIST_SCHEDULER=true to enable)"
        )

    # Recently deleted: nightly 03:00 purge plus a catch-up run now. Needs migration 025
    # (collections.deleted_at); run it before starting this code.
    if os.getenv("DATABASE_URL") and os.getenv("ENABLE_RECENTLY_DELETED_PURGE", "true").lower() == "true":
        try:
            from app.services.recently_deleted import start_purge_scheduler

            await start_purge_scheduler()
            print("[SCHEDULER] ✓ Recently deleted purge scheduled (daily 03:00 node time)")
        except Exception as e:
            print(f"[SCHEDULER] ⚠ Recently deleted purge not started: {e}")

    # PriceCharting values: read once a day at 04:00 node time, plus a catch-up now (15 Nov). Only with a key and
    # listed accounts; a comic already read today (node time) is left alone.
    if os.getenv("DATABASE_URL") and os.getenv("ENABLE_MARKET_VALUE_REFRESH", "true").lower() == "true":
        try:
            from app.services.market_values import start_refresh_scheduler

            await start_refresh_scheduler()
            print("[SCHEDULER] ✓ PriceCharting daily refresh scheduled (daily 04:00 node time)")
        except Exception as e:
            print(f"[SCHEDULER] ⚠ PriceCharting daily refresh not started: {e}")

    # Auth provider startup check
    _auth_provider = os.getenv("AUTH_PROVIDER", "local").lower()
    if _auth_provider == "cognito":
        _pool = os.getenv("COGNITO_USER_POOL_ID")
        _client = os.getenv("COGNITO_CLIENT_ID")
        if _pool and _client:
            print(f"[Auth] \u2713 Cognito JWT verification enabled (pool: {_pool})")
        else:
            print(
                "[Auth] \u26a0 AUTH_PROVIDER=cognito but COGNITO_USER_POOL_ID / "
                "COGNITO_CLIENT_ID not set \u2014 all authenticated requests will fail."
            )
    else:
        _jwt_ok = bool(os.getenv("JWT_SECRET_KEY"))
        _jwt_msg = "\u2713 JWT_SECRET_KEY configured" if _jwt_ok else "\u26a0 JWT_SECRET_KEY not set \u2014 token signing will fail"
        print(f"[Auth] Local JWT (HS256) {_jwt_msg}")

    # Stripe configuration check
    _stripe_env = os.getenv("STRIPE_ENV", "test")
    _stripe_key = os.getenv("STRIPE_SECRET_KEY", "")
    if _stripe_env == "production" and _stripe_key.startswith("sk_test_"):
        print(
            "[Stripe] \u26a0 STRIPE_ENV=production but key is a test key (sk_test_*). "
            "Set sk_live_* before launch."
        )
    elif _stripe_env == "production" and not _stripe_key:
        print("[Stripe] \u26a0 STRIPE_ENV=production but STRIPE_SECRET_KEY not set.")
    else:
        print(f"[Stripe] mode={_stripe_env}, key={'set' if _stripe_key else 'not set'}")


@app.on_event("shutdown")
async def shutdown_event():
    """Cleanup resources on shutdown."""
    try:
        from app.services.recently_deleted import stop_purge_scheduler

        await stop_purge_scheduler()
    except Exception as e:
        print(f"[SCHEDULER] ⚠ Error stopping Recently deleted purge: {e}")
    try:
        from app.services.market_values import stop_refresh_scheduler

        await stop_refresh_scheduler()
    except Exception as e:
        print(f"[SCHEDULER] ⚠ Error stopping the PriceCharting daily refresh: {e}")
    # Stop background scheduler gracefully
    if os.getenv("ENABLE_WANTLIST_SCHEDULER", "false").lower() == "true":
        print("[SCHEDULER] Stopping wantlist background polling...")
        try:
            from app.services.wantlist_scheduler import stop_scheduler

            await stop_scheduler()
            print("[SCHEDULER] ✓ Background polling stopped")
        except Exception as e:
            print(f"[SCHEDULER] ⚠ Error stopping scheduler: {e}")


# Rate Limiter Setup
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# CORS Setup
ALLOWED_ORIGINS = {
    # Local dev
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:5174",       # ops-dashboard
    "http://127.0.0.1:5174",      # ops-dashboard
    "http://localhost:5175",       # local audit recovery server
    "http://127.0.0.1:5175",      # local audit recovery server
    f"http://localhost:{settings.bind_port}",
    f"http://127.0.0.1:{settings.bind_port}",
    # A deployment names its own addresses in CORS_ALLOWED_ORIGINS or BETA_ALLOWED_ORIGINS (M3, 12 Nov 2026).
}


def _env_origins(name: str) -> set[str]:
    raw = os.getenv(name, "")
    return {origin.strip() for origin in raw.split(",") if origin.strip()}


app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(
        ALLOWED_ORIGINS
        | _env_origins("CORS_ALLOWED_ORIGINS")
        | _env_origins("BETA_ALLOWED_ORIGINS")
    ),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Strict Origin Middleware
@app.middleware("http")
async def strict_origin_check(request: Request, call_next):
    # Skip origin check for non-browser clients (like curl) which might not send Origin header?
    # Browsers always send Origin for cross-origin requests.
    # For same-origin (if PWA is served from same port), Origin might be null or absent.
    # But PWA is on 5173, Node is on 5030. So it is cross-origin.
    return await call_next(request)


# Strict-mode route policy (app/core/route_policy.py): in beta and production every route below
# needs sign-in unless it is on the reviewed public list, and anything unclassified is operator-only.
# It must be attached before the routers are included; dependencies are copied at include time.
from fastapi import Depends

from app.core.route_policy import strict_route_gate

app.router.dependencies.append(Depends(strict_route_gate))

# Include Routers
app.include_router(routes_health.router, tags=["Health"])
app.include_router(auth.router, tags=["Authentication"])
app.include_router(routes_config.router, tags=["Config"])
app.include_router(routes_analyze.router, tags=["Analyze"])
app.include_router(routes_grade.router, tags=["Finalize"])
app.include_router(routes_public.router, tags=["Public"])
app.include_router(routes_api_v1.router, tags=["Public API v1"])
app.include_router(routes_api_keys.router, tags=["API Keys"])
app.include_router(routes_model.router, tags=["Model"])
app.include_router(routes_pricing.router, tags=["Pricing"])
app.include_router(routes_prices.router, tags=["Prices"])  # /prices/update
app.include_router(routes_market_data.router, tags=["Market Data"])
app.include_router(routes_community.router, tags=["Community"])
app.include_router(routes_grading.router, tags=["Grading"])
app.include_router(routes_grading_pipeline.router, tags=["Grading Pipeline"])
app.include_router(routes_capture.router, tags=["Capture Intake"])
app.include_router(routes_capture_sync.router, tags=["Capture Replica"])
app.include_router(
    routes_slot_plans.router,
    prefix="/grading-pipeline",
    tags=["Slot Plans"],
)
app.include_router(
    routes_grade_scale.router,
    prefix="/grading-pipeline",
    tags=["Grade Scale"],
)
app.include_router(routes_audit.router, tags=["Audit"])
app.include_router(routes_physical_defects.router)
app.include_router(routes_human_link_truth.router)
app.include_router(routes_annotations.router, tags=["Annotations"])
app.include_router(routes_coco_annotations.router, tags=["COCO Annotations"])
app.include_router(comic_identification.router, tags=["Comic Identification"])
app.include_router(routes_comic_id.router, tags=["Comic ID"])
# Before the collection router: its "/{item_id}" would otherwise take "/market-values".
from app.api import routes_market_values
app.include_router(routes_market_values.router, tags=["Market values"])
app.include_router(collection.router, tags=["Collection"])
app.include_router(export.router, tags=["Export"])
app.include_router(routes_quality.router, tags=["Quality"])
app.include_router(routes_pressing.router, tags=["Pressing"])
app.include_router(routes_subscription.router, tags=["Subscription"])
from app.api import routes_account_settings
app.include_router(routes_account_settings.router, tags=["Account settings"])
from app.api import routes_problem_reports
app.include_router(routes_problem_reports.router, tags=["Problem reports"])
app.include_router(routes_inventory.router, tags=["Inventory"])
app.include_router(routes_wantlist.router, tags=["Wantlist"])
app.include_router(
    routes_premium_grading.router,
    prefix="/premium-grading",
    tags=["Premium Grading"],
)
app.include_router(routes_premium_jobs.router, tags=["Premium Jobs"])
app.include_router(routes_admin_metrics.router, tags=["Admin Metrics"])
app.include_router(routes_admin_accounts.router, tags=["Admin Accounts"])

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=settings.bind_port, reload=True)
