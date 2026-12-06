#!/usr/bin/env python
"""Remove every value taken from a price source (2026-11-14).

PriceCharting's terms ask for everything taken from their API or CSV to be purged when the
subscription ends. Their data lives only in ``market_value_matches`` and ``market_value_readings``
(never on collection rows), so this removes it all:

    python scripts/purge_market_values.py --source pricecharting --yes

Without --yes it prints what it would remove and removes nothing.
"""
import argparse
import os
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", required=True)
    parser.add_argument("--yes", action="store_true", help="really remove them")
    args = parser.parse_args()

    from app.core.database import get_session_factory
    from app.models.db_models import MarketValueMatch, MarketValueReading

    with get_session_factory()() as db:
        counts = {model.__tablename__: db.query(model).filter_by(source=args.source).count()
                  for model in (MarketValueMatch, MarketValueReading)}
        if args.yes:
            for model in (MarketValueReading, MarketValueMatch):
                db.query(model).filter_by(source=args.source).delete()
            db.commit()
    print(("removed" if args.yes else "would remove"), " ".join(f"{t}={n}" for t, n in counts.items()))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.exit(main())
