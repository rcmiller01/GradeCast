#!/usr/bin/env python
"""PriceCharting values for comics already in the collection (2026-11-14).

Run it where the API runs, with the API's environment (DATABASE_URL, PRICING_PROVIDER_KEY,
PRICECHARTING_VIEWER_IDS):

    python scripts/backfill_market_values.py              search every graded comic not yet searched
    python scripts/backfill_market_values.py --refresh    also fetch today's prices for matched comics
    python scripts/backfill_market_values.py --search-again   search comics still waiting for a pick again
                                                              (their covers and likeness to the owner's photo)
    python scripts/backfill_market_values.py --name-matched   name comics already matched from the GCD copy
                                                              (GCD_DATABASE_URL), as the owner's correction

Only accounts in PRICECHARTING_VIEWER_IDS are touched. A comic is matched here only when exactly one
plain-edition PriceCharting comic has its title, issue and year; the rest wait for the owner's pick
on the comic's page. PriceCharting allows one call a second, so 12 comics take about 15 seconds.
Prints counts only, never the key.
"""
import argparse
import os
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--refresh", action="store_true", help="fetch new prices for comics already matched")
    parser.add_argument("--search-again", action="store_true", help="search comics still waiting for a pick again")
    parser.add_argument("--name-matched", action="store_true", help="name matched comics without a GCD issue, from GCD")
    args = parser.parse_args()

    from app.core.database import get_session_factory
    from app.services import market_values

    viewers = sorted(market_values.viewer_ids())
    if not viewers:
        raise SystemExit("PRICECHARTING_VIEWER_IDS is empty: no account may see PriceCharting values.")
    if args.name_matched:                  # GCD only: no PriceCharting call
        with get_session_factory()() as db:
            named = market_values.name_matched(db, viewers)
            db.commit()
        print(" ".join(f"{name}={count}" for name, count in named.items()), f"accounts={len(viewers)}")
        return 1 if named["unavailable"] else 0
    pc = market_values.client()            # refuses without PRICING_PROVIDER_KEY
    with get_session_factory()() as db:
        done = market_values.backfill(db, pc, viewers, refresh_matched=args.refresh, search_again=args.search_again)
        db.commit()
    print(" ".join(f"{name}={count}" for name, count in done.items()), f"accounts={len(viewers)}")
    return 1 if done["failed"] else 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.exit(main())
