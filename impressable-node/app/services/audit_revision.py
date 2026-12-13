"""Immutable scoring evidence for one capture revision. Never diff mutable event history."""
from __future__ import annotations

from app.core.audit_guide import audit_guide

# Persist only the fields needed to explain a reading. No photos, model messages,
# user notes, account identifiers, or URLs go in these projections.
_FIELDS = ("family", "status", "bbox", "polygon", "severityBand", "attachmentState", "defectCount",
           "colorBreak", "viewMatch", "rejectionReason", "canonicalDuplicateProposalId")
_VIEWS = {"front_flat": "Front cover", "front_angled": "Front angle", "back_flat": "Back cover",
          "back_angled": "Back angle", "centerfold": "Centerfold"}
_LABELS = {"family": "Type", "status": "Decision", "bbox": "Box", "polygon": "Outline",
           "severityBand": "Severity", "attachmentState": "Condition", "defectCount": "Count",
           "colorBreak": "Color break", "viewMatch": "Flat match", "rejectionReason": "Rejection",
           "canonicalDuplicateProposalId": "Duplicate link", "pageColor": "Page condition"}
_GUIDE = audit_guide()


def evidence(cases: list[dict]) -> dict:
    """Use the server's original import for the baseline, never a client-supplied original."""
    paper = next((c.get("pageColor") for c in cases if c.get("pageColor") not in (None, "unknown")), "unknown")
    rows = [{"view": c["view"], "id": p["id"], **{f: p.get(f) for f in _FIELDS}}
            for c in cases for p in c["proposals"]]
    return {"page": paper, "rows": sorted(rows, key=lambda r: (r["view"], r["id"]))}


def _changes(before: dict, after: dict):
    if before["page"] != after["page"]:
        yield {"field": "pageColor", "before": before["page"], "after": after["page"]}
    old, new = [{(r["view"], r["id"]): r for r in e["rows"]} for e in (before, after)]
    for key in sorted(old.keys() | new.keys()):
        a, b = old.get(key), new.get(key)
        common = {"view": key[0], "id": key[1], "family": (b or a)["family"]}
        if not a or not b:
            yield {**common, "field": "added" if b else "removed", "before": a, "after": b}
            continue
        for field in _FIELDS:
            if a[field] == b[field]:
                continue
            if field == "status" and a[field] in ("pending", "needs_review") and b[field] == "accepted":
                continue  # accepting a suggested mark alone is not a correction
            yield {**common, "field": field, "before": a[field], "after": b[field]}


def revision(snapshot: dict, source: dict) -> dict:
    reviewed = evidence(snapshot["cases"])
    prior = source.get("audit_revision") or {}
    original = prior.get("original") or snapshot.get("_worker_evidence")
    previous = prior.get("reviewed") or snapshot.get("_prior_evidence")
    # A pre-upgrade audit may be complete but not yet locked. Do not infer
    # unobserved original answers from a final box.
    reference = previous or original
    return {"original": original, "reviewed": reviewed,
            "compared_to": "prior_review" if previous else "worker" if original else "unavailable",
            "edits": list(_changes(reference, reviewed)) if reference else []}


def _words(value):
    return str(value).replace("_", " ")


def _value(field, value):
    if value is None:
        return "automatic" if field == "viewMatch" else "unknown"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if field == "severityBand" and 1 <= value <= 5:
        return _GUIDE["bands"][value - 1]
    if field == "bbox":
        return "(" + ", ".join(str(round(n)) for n in value) + ")"
    if field == "polygon":
        return f"{len(value)} vertices"
    if field == "viewMatch":
        return "same mark" if value.get("mode") == "same" else "separate"
    if field == "canonicalDuplicateProposalId":
        return "linked"
    return _words(value)


def _describe(edit: dict) -> str:
    field = edit["field"]
    prefix = ""
    if "view" in edit:
        prefix = f"{_VIEWS.get(edit['view'], 'Photo')} · {_words(edit['family'])} · "
    if field in ("added", "removed"):
        return prefix + field.capitalize()
    a, b = _value(field, edit["before"]), _value(field, edit["after"])
    detail = f"{a} → {b}" if a != b else "changed"
    return f"{prefix}{_LABELS[field]} {detail}"


def _pair_note(pair):
    answer = pair["resolved"]
    kind = _GUIDE["kinds"].get(pair["family"], {})
    name = next((s["label"] for s in kind.get("states", []) if s["id"] == answer["state"]), None)
    if not name and answer["band"]:
        name = _GUIDE["bands"][answer["band"] - 1]
    parts = ["Counted once", name]
    if answer["count"]:
        noun = "ticks" if kind.get("count_bands") else "marks"
        parts.append(f"{answer['count']} {noun}" if answer["count"] > 1 else f"1 {noun[:-1]}")
    if answer["color_break"] is not None:
        parts.append("color broken" if answer["color_break"] else "color intact")
    return " · ".join(p for p in parts if p)


def explain(rows: list[dict], telemetry: dict) -> dict | None:
    """Label both observations with the actual shared answer used to calculate the grade."""
    saved = telemetry.get("audit_revision")
    matches = telemetry.get("audit_view_matches")
    if not saved or not matches:
        return None
    by_key = {(row["view"], row["id"]): row for row in rows}
    for row in rows:
        row["counted"] = row["status"] in ("added", "kept")
    for pair in matches["pairs"]:
        note = _pair_note(pair)
        for role, other in (("flat", "angled"), ("angled", "flat")):
            item = pair[role]
            row = by_key.get((item["view"], item["id"]))
            if row:
                row["counted"] = role == "flat"
                source = "You linked this mark to" if pair["method"] == "reviewer" else "Auto-matched with"
                row["grade_note"] = f"{source} the {other} photo · {note}"
    for edge in matches.get("ambiguous", []):
        row = by_key.get((edge["flat_view"].replace("_flat", "_angled"), edge["angled_id"]))
        if row:
            row["grade_note"] = "Several matches possible · counted separately"
    observed = sum(r["status"] in ("kept", "added") for r in rows)
    return {"compared_to": saved["compared_to"], "changes": [_describe(e) for e in saved["edits"]],
            "page": (telemetry.get("paper") or {}).get("effective") or "unknown",
            "observed_boxes": observed, "linked_pairs": len(matches["pairs"]),
            "counted_boxes": sum(r["counted"] for r in rows)}
