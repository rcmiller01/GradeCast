"""
Wantlist Background Polling Scheduler

Periodically polls marketplaces (eBay, Mercari, etc.) for comic listings
that match user wantlist rules. Creates DealMatch alerts when matches
are found below the user's maximum buy price.

Architecture:
- APScheduler with AsyncIOScheduler for non-blocking background tasks
- Query fingerprinting to deduplicate searches across multiple users
- Adaptive polling intervals based on demand and rate limits
- Backoff strategy for rate limiting and error handling

Polling Strategy:
- High priority rules: Every 5 minutes
- Medium priority: Every 15 minutes
- Low priority: Every 30 minutes
- Automatically adjusts based on rate limits and errors

Usage:
    from app.services.wantlist_scheduler import start_scheduler, stop_scheduler

    # In main.py startup
    await start_scheduler()

    # In main.py shutdown
    await stop_scheduler()
"""

import asyncio
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional
from uuid import uuid4

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# JSON-file backed store for dev mode
_DATA_DIR = Path(__file__).parent.parent.parent / "data" / "wantlist"
_DATA_DIR.mkdir(parents=True, exist_ok=True)


def _load_rules() -> List[Dict]:
    """Load wantlist rules from JSON file."""
    rules_file = _DATA_DIR / "rules.json"
    if rules_file.exists():
        with open(rules_file) as f:
            return json.load(f)
    return []


def _save_rules(rules: List[Dict]):
    """Persist wantlist rules to JSON file."""
    rules_file = _DATA_DIR / "rules.json"
    with open(rules_file, "w") as f:
        json.dump(rules, f, indent=2, default=str)


def _load_matches() -> List[Dict]:
    """Load deal matches from JSON file."""
    matches_file = _DATA_DIR / "matches.json"
    if matches_file.exists():
        with open(matches_file) as f:
            return json.load(f)
    return []


def _save_matches(matches: List[Dict]):
    """Persist deal matches to JSON file."""
    matches_file = _DATA_DIR / "matches.json"
    with open(matches_file, "w") as f:
        json.dump(matches, f, indent=2, default=str)

# Global scheduler instance
_scheduler: Optional[AsyncIOScheduler] = None


# =============================================================================
# Scheduler Management
# =============================================================================


async def start_scheduler():
    """Initialize and start the background polling scheduler."""
    global _scheduler

    if _scheduler is not None:
        logger.warning("Scheduler already running")
        return

    logger.info("Starting wantlist background polling scheduler...")

    _scheduler = AsyncIOScheduler()

    # Register polling jobs with different intervals
    _scheduler.add_job(
        poll_high_priority_rules,
        trigger=IntervalTrigger(minutes=5),
        id="poll_high_priority",
        name="Poll High Priority Wantlist Rules",
        replace_existing=True,
    )

    _scheduler.add_job(
        poll_medium_priority_rules,
        trigger=IntervalTrigger(minutes=15),
        id="poll_medium_priority",
        name="Poll Medium Priority Wantlist Rules",
        replace_existing=True,
    )

    _scheduler.add_job(
        poll_low_priority_rules,
        trigger=IntervalTrigger(minutes=30),
        id="poll_low_priority",
        name="Poll Low Priority Wantlist Rules",
        replace_existing=True,
    )

    # Housekeeping job - cleanup old matches, update stats
    _scheduler.add_job(
        housekeeping,
        trigger=IntervalTrigger(hours=1),
        id="housekeeping",
        name="Wantlist Housekeeping",
        replace_existing=True,
    )

    _scheduler.start()
    logger.info("Scheduler started successfully")


async def stop_scheduler():
    """Stop the background scheduler gracefully."""
    global _scheduler

    if _scheduler is None:
        logger.warning("Scheduler not running")
        return

    logger.info("Stopping wantlist background polling scheduler...")
    _scheduler.shutdown(wait=True)
    _scheduler = None
    logger.info("Scheduler stopped successfully")


def get_scheduler_status() -> Dict:
    """Get current scheduler status and job information."""
    global _scheduler

    if _scheduler is None:
        return {"running": False, "jobs": [], "status": "Scheduler not started"}

    jobs = []
    for job in _scheduler.get_jobs():
        jobs.append(
            {
                "id": job.id,
                "name": job.name,
                "next_run_time": (
                    job.next_run_time.isoformat() if job.next_run_time else None
                ),
                "trigger": str(job.trigger),
            }
        )

    return {
        "running": _scheduler.running,
        "jobs": jobs,
        "status": "Scheduler running" if _scheduler.running else "Scheduler stopped",
    }


# =============================================================================
# Polling Jobs
# =============================================================================


async def _poll_rules_at_priority(priority: int):
    """Generic polling function for rules at a given priority level."""
    rules = _load_rules()
    priority_rules = [r for r in rules if r.get("priority") == priority and r.get("tracking_enabled", True)]

    rules_polled = 0
    matches_found = 0

    for rule in priority_rules:
        last_poll = rule.get("last_poll_at")
        last_poll_dt = datetime.fromisoformat(last_poll) if last_poll else None
        backoff = rule.get("backoff_until")
        backoff_dt = datetime.fromisoformat(backoff) if backoff else None

        if not should_poll_query(
            last_poll_at=last_poll_dt,
            interval_seconds=rule.get("interval_seconds", 300),
            backoff_until=backoff_dt,
        ):
            continue

        try:
            listings = await poll_ebay_for_rule(rule["id"], rule)
            rules_polled += 1

            for listing in listings:
                max_price = rule.get("max_buy_price", float("inf"))
                total_cost = listing.get("total_cost", listing.get("price", float("inf")))
                if total_cost <= max_price:
                    match_id = await create_deal_match(
                        rule["id"], rule.get("user_id", ""), "ebay", listing
                    )
                    if match_id:
                        matches_found += 1
                        if rule.get("alert_frequency") == "instant":
                            await send_instant_alert(match_id, rule.get("user_email", rule.get("user_id", "")))

            rule["last_poll_at"] = datetime.utcnow().isoformat()
        except Exception as e:
            logger.error(f"Error polling rule {rule.get('id')}: {e}")
            rule["error_count"] = rule.get("error_count", 0) + 1

    _save_rules(rules)
    return rules_polled, matches_found


async def poll_high_priority_rules():
    """Poll high priority wantlist rules (priority=1)."""
    logger.info("Polling high priority wantlist rules...")
    try:
        rules_polled, matches_found = await _poll_rules_at_priority(1)
        logger.info(f"High priority poll complete: {rules_polled} rules polled, {matches_found} matches found")
    except Exception as e:
        logger.error(f"Error polling high priority rules: {e}", exc_info=True)


async def poll_medium_priority_rules():
    """Poll medium priority wantlist rules (priority=2)."""
    logger.info("Polling medium priority wantlist rules...")
    try:
        rules_polled, matches_found = await _poll_rules_at_priority(2)
        logger.info(f"Medium priority poll complete: {rules_polled} rules polled, {matches_found} matches found")
    except Exception as e:
        logger.error(f"Error polling medium priority rules: {e}", exc_info=True)


async def poll_low_priority_rules():
    """Poll low priority wantlist rules (priority=3)."""
    logger.info("Polling low priority wantlist rules...")
    try:
        rules_polled, matches_found = await _poll_rules_at_priority(3)
        logger.info(f"Low priority poll complete: {rules_polled} rules polled, {matches_found} matches found")
    except Exception as e:
        logger.error(f"Error polling low priority rules: {e}", exc_info=True)


async def housekeeping():
    """Remove expired matches older than 7 days, log stats."""
    logger.info("Running wantlist housekeeping...")
    try:
        matches = _load_matches()
        now = datetime.utcnow()
        original_count = len(matches)
        matches = [
            m for m in matches
            if (now - datetime.fromisoformat(m.get("created_at", now.isoformat()))).days < 7
        ]
        removed = original_count - len(matches)
        _save_matches(matches)

        rules = _load_rules()
        active = sum(1 for r in rules if r.get("tracking_enabled", True))
        logger.info(f"Housekeeping complete: removed {removed} old matches, {active} active rules")
    except Exception as e:
        logger.error(f"Error during housekeeping: {e}", exc_info=True)


# =============================================================================
# Marketplace Polling Logic (Stubs)
# =============================================================================


async def poll_ebay_for_rule(rule_id: str, query_params: Dict) -> List[Dict]:
    """
    Poll eBay for listings matching a wantlist rule.

    Returns list of matching listings with:
    - listing_id
    - listing_url
    - listing_title
    - price
    - shipping_cost
    - seller_name
    - seller_feedback
    - condition_description
    - image_url
    - listing_type (buy_it_now or auction)
    - auction_end_time (if auction)
    """
    from app.services.ebay_client import get_ebay_client

    try:
        client = get_ebay_client()

        # Build search keywords
        series = query_params.get("series_name", "")
        issue = query_params.get("issue_number", "")
        keywords = f"{series} {issue}".strip()

        if not keywords:
            logger.warning(f"No search keywords for rule {rule_id}")
            return []

        # Search eBay
        listings = await client.search(
            keywords=keywords,
            category_id="63",  # Comic Books
            max_price=query_params.get("max_price"),
            condition=query_params.get("condition"),
            listing_type=query_params.get("listing_type", "ALL"),
            sort="newlyListed",  # Get newest listings first
            limit=50,
        )

        logger.info(f"Found {len(listings)} eBay listings for rule {rule_id}")

        # Convert to dict format
        results = []
        for listing in listings:
            results.append(
                {
                    "provider": "ebay",
                    "listing_id": listing.listing_id,
                    "title": listing.title,
                    "price": listing.price,
                    "currency": listing.currency,
                    "shipping_cost": listing.shipping_cost,
                    "total_cost": listing.total_cost,
                    "url": listing.url,
                    "image_url": listing.image_url,
                    "seller_name": listing.seller_name,
                    "seller_feedback_score": listing.seller_feedback_score,
                    "seller_feedback_percent": listing.seller_feedback_percent,
                    "listing_type": listing.listing_type,
                    "condition": listing.condition,
                    "condition_description": listing.condition_description,
                    "auction_end_time": (
                        listing.auction_end_time.isoformat()
                        if listing.auction_end_time
                        else None
                    ),
                    "location": listing.location,
                    "raw_data": listing.raw_data,
                }
            )

        return results

    except Exception as e:
        logger.error(f"Error polling eBay for rule {rule_id}: {e}", exc_info=True)

        # Check if rate limited
        if "rate limit" in str(e).lower():
            logger.warning(f"eBay rate limit hit for rule {rule_id}")
            # TODO: Update query fingerprint with backoff_until

        return []


async def poll_mercari_for_rule(rule_id: str, query_params: Dict) -> List[Dict]:
    """Poll Mercari for matching listings."""
    # TODO: Implement Mercari API integration (if API available)
    # Otherwise, may need web scraping (respect robots.txt)

    logger.debug(f"Polling Mercari for rule {rule_id} with params: {query_params}")
    return []


async def poll_whatnot_for_rule(rule_id: str, query_params: Dict) -> List[Dict]:
    """Poll Whatnot for matching listings."""
    # TODO: Implement Whatnot API integration

    logger.debug(f"Polling Whatnot for rule {rule_id} with params: {query_params}")
    return []


async def poll_mycomicshop_for_rule(rule_id: str, query_params: Dict) -> List[Dict]:
    """Poll MyComicShop for matching listings."""
    # TODO: Implement MyComicShop integration
    # They have an API: https://www.mycomicshop.com/webservices

    logger.debug(f"Polling MyComicShop for rule {rule_id} with params: {query_params}")
    return []


# =============================================================================
# Helper Functions
# =============================================================================


def should_poll_query(
    last_poll_at: Optional[datetime],
    interval_seconds: int,
    backoff_until: Optional[datetime],
) -> bool:
    """
    Determine if a query fingerprint should be polled now.

    Respects:
    - Minimum polling interval
    - Backoff period (for rate limiting/errors)
    """
    now = datetime.utcnow()

    # Check if we're in a backoff period
    if backoff_until and now < backoff_until:
        return False

    # Check if enough time has passed since last poll
    if last_poll_at is None:
        return True

    next_poll_time = last_poll_at + timedelta(seconds=interval_seconds)
    return now >= next_poll_time


def calculate_adaptive_interval(
    base_interval: int, error_count: int, subscriber_count: int, rate_limited: bool
) -> int:
    """
    Calculate adaptive polling interval based on:
    - Error count (increase interval on errors)
    - Subscriber demand (decrease interval for high demand)
    - Rate limiting status (increase interval if rate limited)

    Returns interval in seconds.
    """
    interval = base_interval

    # Increase interval on errors (exponential backoff)
    if error_count > 0:
        interval = min(interval * (2 ** min(error_count, 5)), 3600)  # Max 1 hour

    # Decrease interval for high demand (more subscribers)
    if subscriber_count > 10:
        interval = max(interval // 2, 60)  # Min 1 minute

    # Increase interval if rate limited
    if rate_limited:
        interval = min(interval * 4, 7200)  # Max 2 hours

    return interval


async def create_deal_match(
    wantlist_rule_id: str, user_id: str, provider: str, listing_data: Dict
) -> Optional[str]:
    """
    Create a DealMatch record. Returns match ID if created, None if duplicate.
    """
    matches = _load_matches()

    # Dedup check
    listing_id = listing_data.get("listing_id", listing_data.get("title", ""))
    for m in matches:
        if m.get("wantlist_rule_id") == wantlist_rule_id and m.get("listing_id") == listing_id:
            return None  # duplicate

    match = {
        "match_id": str(uuid4()),
        "wantlist_rule_id": wantlist_rule_id,
        "user_id": user_id,
        "provider": provider,
        "listing_id": listing_id,
        "created_at": datetime.utcnow().isoformat(),
        "notified": False,
        **{k: v for k, v in listing_data.items() if k != "raw_data"},
    }
    matches.append(match)
    _save_matches(matches)

    logger.info(f"Created deal match {match['match_id']} for rule {wantlist_rule_id}")
    return match["match_id"]


async def send_instant_alert(deal_match_id: str, user_email: str):
    """Send instant email notification for a new deal match.

    Args:
        deal_match_id: The deal match ID to send an alert for.
        user_email: The user's email address (callers must resolve user_id to email).
    """
    try:
        from app.services.email_service import send_email

        matches = _load_matches()
        match = next((m for m in matches if m.get("match_id") == deal_match_id), None)
        if not match:
            return

        subject = f"Deal Alert: {match.get('title', 'Comic Book')} - ${match.get('price', '?')}"
        html_body = f"<h2>New Deal Found!</h2><p>{match.get('title', '')}</p><p>Price: ${match.get('total_cost', match.get('price', '?'))}</p>"

        await send_email(user_email, subject, html_body)

        # Mark as notified
        match["notified"] = True
        _save_matches(matches)

        logger.info(f"Sent instant alert for {deal_match_id} to {user_email}")
    except Exception as e:
        logger.error(f"Failed to send instant alert: {e}")


# =============================================================================
# Exports
# =============================================================================

__all__ = [
    "start_scheduler",
    "stop_scheduler",
    "get_scheduler_status",
]
