"""Key issues from the Grand Comics Database (alpha plan M2.13, roadmap 1.5).

A key here is what GCD's own records support:

- the **first appearance** of a character: its earliest dated appearance that is not a flashback, in
  an issue that is not a variant. When two issues share that date, which came first is unclear and
  neither is named;
- an issue where a character's **origin** is told, or where a character **dies** (GCD's flags);
- only for a character seen in at least 10 dated issues, so a one-off thug does not make an issue a key.
  Each key has a tier from its most-seen character (Robert, 12 Nov: "Major Key 50+, Key 25+, Minor Key
  10+"): ``major`` at 50 issues or more, ``key`` at 25 or more, ``minor`` at 10 or more.

The same person indexed twice is named once, by the shorter name: when GCD links the two as aliases
(relation type 2, "Spider-Man" and "Peter Parker"), or when each name is in the other's description
("Batman (Bruce Wayne)" and "Bruce Wayne (Batman)"). Names are listed by how often the character
appears, most first.

GCD does not record teams, cameo against full appearances, famous covers or print runs, and many books
are not indexed by character at all. Those are not keys here.

**How it ships.** ``scripts/build_gcd_key_issues.py`` reads the GCD copy and writes ``DATA_FILE``, which
ships with the API, so the server needs no GCD copy of its own. The file carries its source, licence
and date: GCD data is CC BY-SA 4.0, so wherever a key is shown the GCD credit line is shown too.

**Matching a comic.** By its GCD issue id when it has one (and only by that). Otherwise by title, issue
number and year: a leading "The", "#" and leading zeros are ignored, and the year may be one off. With
no year nothing is claimed, because one title and number exist in several volumes.
"""
from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

logger = logging.getLogger(__name__)

DATA_FILE = Path(__file__).resolve().parents[1] / "config" / "gcd_key_issues.json"
SOURCE = "Grand Comics Database (comics.org)"
LICENCE = "CC BY-SA 4.0"
TIERS = {"major": 50, "key": 25, "minor": 10}     # Robert, 12 Nov
KINDS = ("first_appearance", "origin", "death")
SHOWN_NAMES = 3

_loaded: Optional[dict] = None
_index: Optional[dict] = None
_missing_logged = False


# --- building the list -----------------------------------------------------------------------------

def _year(key_date: str) -> Optional[int]:
    try:
        return int((key_date or "")[:4])
    except ValueError:
        return None


def _display_names(characters: list[int], names: Mapping[int, Mapping[str, str]], counts: Mapping[int, int],
                   aliases: frozenset = frozenset()) -> list[str]:
    """Names for an issue, most-seen first, each person once."""
    ordered = sorted(set(characters), key=lambda cid: (-counts.get(cid, 0), names[cid]["name"]))
    dropped: set[int] = set()
    for first in ordered:
        for second in ordered:
            if first >= second or first in dropped or second in dropped:
                continue
            a, b = names[first], names[second]
            linked = frozenset((first, second)) in aliases
            described = (a["name"] and b["name"] and a["name"] in (b.get("disambiguation") or "")
                         and b["name"] in (a.get("disambiguation") or ""))
            if linked or described:
                longer = second if len(b["name"]) > len(a["name"]) else first if len(a["name"]) > len(b["name"]) else (
                    second if counts.get(second, 0) <= counts.get(first, 0) else first)
                dropped.add(longer)
    shown: list[str] = []
    for cid in ordered:
        name = names[cid]["name"]
        if cid not in dropped and name not in shown:
            shown.append(name)
    return shown


def build(appearances: Iterable[Mapping[str, Any]], issues: Mapping[int, Mapping[str, Any]],
          characters: Mapping[int, Mapping[str, str]], *, tiers: Mapping[str, int] = TIERS,
          built_at: str, gcd_as_of: str, aliases: Iterable[tuple[int, int]] = ()) -> dict:
    """The key list from GCD's character appearances. Pure: the build script does the reading."""
    dated = {issue_id: issue for issue_id, issue in issues.items()
             if not issue.get("is_variant") and _year(issue.get("key_date", "")) is not None}
    seen: dict[int, set[int]] = defaultdict(set)
    earliest: dict[int, tuple[str, set[int]]] = {}
    flagged: dict[str, dict[int, list[int]]] = {"origin": defaultdict(list), "death": defaultdict(list)}
    for row in appearances:
        issue_id, cid = int(row["issue_id"]), int(row["character_id"])
        issue = dated.get(issue_id)
        if issue is None or cid not in characters:
            continue
        seen[cid].add(issue_id)
        if not row.get("is_flashback"):
            date = issue["key_date"]
            known = earliest.get(cid)
            if known is None or date < known[0]:
                earliest[cid] = (date, {issue_id})
            elif date == known[0]:
                known[1].add(issue_id)
        if row.get("is_origin"):
            flagged["origin"][issue_id].append(cid)
        if row.get("is_death"):
            flagged["death"][issue_id].append(cid)
    counts = {cid: len(found) for cid, found in seen.items()}
    linked = frozenset(frozenset(pair) for pair in aliases)
    floor = min(tiers.values())
    notable = {cid for cid, count in counts.items() if count >= floor}

    def tier(cids: list[int]) -> str:
        most = max(counts[cid] for cid in cids)
        return next(name for name, at in sorted(tiers.items(), key=lambda pair: -pair[1]) if most >= at)

    by_issue: dict[int, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    unclear = 0
    for cid in notable:
        if cid not in earliest:
            continue
        _date, first_issues = earliest[cid]
        if len(first_issues) > 1:
            unclear += 1
            continue
        by_issue[next(iter(first_issues))]["first_appearance"].append(cid)
    for kind in ("origin", "death"):
        for issue_id, cids in flagged[kind].items():
            for cid in cids:
                if cid in notable:
                    by_issue[issue_id][kind].append(cid)

    entries = []
    for issue_id, kinds in by_issue.items():
        issue = dated[issue_id]
        keys = [{"kind": kind, "names": _display_names(kinds[kind], characters, counts, linked), "tier": tier(kinds[kind])}
                for kind in KINDS if kinds.get(kind)]
        entries.append({"issue_id": issue_id, "series": issue["series"], "series_began": issue.get("series_began"),
                        "publisher": issue.get("publisher"), "number": issue["number"], "key_date": issue["key_date"],
                        "keys": keys})
    entries.sort(key=lambda entry: (entry["series"], entry["series_began"] or 0, entry["number"], entry["issue_id"]))
    return {"source": SOURCE, "licence": LICENCE, "tiers": dict(tiers), "built_at": built_at, "gcd_as_of": gcd_as_of,
            "rules": "first appearance: earliest dated non-flashback appearance in a non-variant issue, none when two "
                     "issues share the date; origin and death: GCD's flags; only characters seen in at least "
                     f"{floor} dated issues; tiers by the most-seen character: "
                     + ", ".join(f"{name} {at}+" for name, at in sorted(tiers.items(), key=lambda pair: -pair[1])),
            "unclear_first_appearances": unclear, "issues": entries}


# --- reading the list --------------------------------------------------------------------------------

def _title(value: Any) -> str:
    text = re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()
    return text[4:] if text.startswith("the ") else text


def _number(value: Any) -> str:
    text = str(value or "").strip().lstrip("#").strip()
    return text.lstrip("0") or ("0" if text else "")


def use(data: Optional[dict]) -> None:
    """Use this list instead of the shipped file (tests), or None to read the file again."""
    global _loaded, _index
    _loaded, _index = data, None


def load() -> Optional[dict]:
    """The shipped list, or None when it is not there (then nothing is claimed)."""
    global _loaded, _missing_logged
    if _loaded is None:
        try:
            _loaded = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            if not _missing_logged:
                logger.warning("key issue list not available (%s): no comic is shown as a key", type(exc).__name__)
                _missing_logged = True
            return None
    return _loaded


def _lookup() -> Optional[dict]:
    global _index
    data = load()
    if data is None:
        return None
    if _index is None:
        by_id, by_name = {}, defaultdict(list)
        for entry in data.get("issues", []):
            by_id[int(entry["issue_id"])] = entry
            by_name[(_title(entry["series"]), _number(entry["number"]))].append(entry)
        _index = {"id": by_id, "name": by_name}
    return _index


def keys_for(item: Mapping[str, Any]) -> list[dict]:
    """What makes this comic a key, or [] when nothing sure is known."""
    index = _lookup()
    if index is None:
        return []
    gcd_id = item.get("gcd_issue_id")
    if gcd_id:
        try:
            entry = index["id"].get(int(gcd_id))
        except (TypeError, ValueError):
            entry = None
    else:
        title, number, year = _title(item.get("title")), _number(item.get("issue_number")), item.get("year")
        if not title or not number or not year:
            return []
        try:
            year = int(year)
        except (TypeError, ValueError):
            return []
        found = [entry for entry in index["name"].get((title, number), [])
                 if (_year(entry["key_date"]) or 0) - 1 <= year <= (_year(entry["key_date"]) or 0) + 1]
        entry = found[0] if len(found) == 1 else None
    if entry is None:
        return []
    return [{"kind": key["kind"], "names": key["names"][:SHOWN_NAMES], "more": max(0, len(key["names"]) - SHOWN_NAMES),
             "tier": key.get("tier", "key")}
            for key in entry["keys"]]
