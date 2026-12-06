"""Portfolio projections from per-copy valuation snapshots, with explicit estimates."""

from datetime import date, timedelta


def build_portfolio(owned_items, snapshots, *, today: date) -> dict:
    start = today - timedelta(days=365)
    by_item = {str(item.id): [] for item in owned_items}
    for row in snapshots:
        key = str(row.collection_item_id)
        if key in by_item and row.value is not None and row.recorded_at.date() <= today:
            by_item[key].append(row)
    for rows in by_item.values():
        rows.sort(key=lambda row: row.recorded_at)

    history = [{"date": (start + timedelta(days=i)).isoformat(), "value": 0.0,
                "is_estimate": False} for i in range(366)]
    total = 0.0
    estimated = False
    changes = []
    for item in owned_items:
        rows = by_item[str(item.id)]
        fallback = float(item.fmv_value) if item.fmv_value is not None else 0.0
        current = float(rows[-1].value) if rows else fallback
        total += current
        estimated |= not rows and item.fmv_value is None
        prior = next((float(row.value) for row in reversed(rows)
                      if row.recorded_at.date() <= today - timedelta(days=30)), None)
        if prior is not None:
            delta = current - prior
            changes.append({"collection_item_id": str(item.id), "title": item.title,
                            "issue_number": item.issue_number, "current_value": round(current, 2),
                            "delta": round(delta, 2),
                            "delta_pct": round(delta / prior * 100, 2) if prior else None})
        cursor = 0
        known = None
        for point in history:
            day = date.fromisoformat(point["date"])
            while cursor < len(rows) and rows[cursor].recorded_at.date() <= day:
                known = float(rows[cursor].value)
                cursor += 1
            # Before the first observation, carry only an explicitly marked
            # estimate. Multiple updates in a day replace this copy's value.
            point["value"] += known if known is not None else fallback
            point["is_estimate"] |= known is None
    for point in history:
        point["value"] = round(point["value"], 2)
    return {"total_value": round(total, 2), "is_estimate": estimated,
            "history": history,
            "gainers": sorted((c for c in changes if c["delta"] > 0),
                              key=lambda c: c["delta"], reverse=True)[:5],
            "losers": sorted((c for c in changes if c["delta"] < 0),
                             key=lambda c: c["delta"])[:5]}
