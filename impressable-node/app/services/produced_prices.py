"""Money the app produces is kept back from accounts (alpha plan M2.8).

Prices are off for the alpha: "no price appears that did not come from the tester or a licensed
source". There is no licensed source yet, so the only money an account is shown is what it typed
itself (what it paid for a comic).

A worker result carries money the app produced: the value before and after pressing, the return on
pressing, and two fixed costs that are on every result (a 15.00 press and a 45.00 grading fee). The
stored result is evidence and is not changed. ``without`` gives the copy that goes to the account.

The collection's own estimated value (``collections.fmv_value``) is kept back where rows are read:
``postgres_collection_adapter``, ``collection_changes``, ``recently_deleted`` and the portfolio route.
Nothing writes it any more (``capture_collection``).

A licensed source, when there is one, gets its own table and its own way out, with the source named on
every value. It does not come back through these fields.
"""

from __future__ import annotations

from typing import Any

# The names under which a worker result, or its projection for a client, carries produced money.
RESULT_MONEY = frozenset({
    "estimated_current_value", "estimated_pressed_value", "estimated_pressing_cost", "estimated_grading_fee",
    "roi_percentage", "pressing_roi_percentage", "fmv_current", "fmv_potential",
})


def without(payload: Any) -> Any:
    """A copy of a worker result, or of its projection, with the produced money left out.

    The keys are dropped, not set to null: a client that hands the result back for checking then gets
    the model's own defaults, where a null would be refused.
    """
    if isinstance(payload, dict):
        return {key: without(value) for key, value in payload.items() if key not in RESULT_MONEY}
    if isinstance(payload, list):
        return [without(value) for value in payload]
    return payload
