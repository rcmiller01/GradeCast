#!/usr/bin/env python
"""Build the key issue list from a GCD copy (alpha plan M2.13).

    python scripts/build_gcd_key_issues.py --gcd-url postgresql://user:pass@host:port/gcd [--out PATH]

Reads the Grand Comics Database copy (read only: it runs SELECTs and nothing else) and writes
``app/config/gcd_key_issues.json``, which ships with the API. The rules are in
``app/services/key_issues.py``. The address is asked for every time, so the list is never built from
a database by accident. Prints counts, and the five well-known first appearances the tests check.

GCD data is CC BY-SA 4.0; the file records its source and licence, and the app shows the credit line
wherever a key is shown.
"""
import argparse
import json
import os
import sys
import time
from datetime import date
from pathlib import Path

APPEARANCES = """
select nd.character_id, s.issue_id, sc.is_flashback, sc.is_origin, sc.is_death
from gcd_story_character sc
join gcd_character_name_detail nd on nd.id = sc.character_id and nd.deleted = 0
join gcd_story s on s.id = sc.story_id and s.deleted = 0
where sc.deleted = 0
"""
ISSUES = """
select i.id, se.name, se.year_began, p.name, i.number, i.key_date, i.variant_of_id is not null
from gcd_issue i
join gcd_series se on se.id = i.series_id
left join gcd_publisher p on p.id = se.publisher_id
where i.deleted = 0 and i.id in (
  select distinct s.issue_id from gcd_story s
  join gcd_story_character sc on sc.story_id = s.id and sc.deleted = 0
  where s.deleted = 0)
"""
CHARACTERS = "select id, name, disambiguation from gcd_character where deleted = 0"
AS_OF = "select max(modified)::date from gcd_story_character"
# "alias of" / "secret identity of": the same person under a hero name and a civilian name.
ALIASES = "select from_character_id, to_character_id from gcd_character_relation where relation_type_id = 2"


def read(url: str):
    import psycopg2

    with psycopg2.connect(url) as connection:
        connection.set_session(readonly=True)
        with connection.cursor() as cursor:
            cursor.execute(CHARACTERS)
            characters = {row[0]: {"name": row[1], "disambiguation": row[2] or ""} for row in cursor}
            cursor.execute(ISSUES)
            issues = {row[0]: {"series": row[1], "series_began": row[2], "publisher": row[3], "number": row[4],
                               "key_date": row[5] or "", "is_variant": bool(row[6])} for row in cursor}
            cursor.execute(AS_OF)
            as_of = str(cursor.fetchone()[0])
            cursor.execute(ALIASES)
            aliases = [(row[0], row[1]) for row in cursor]
        with connection.cursor(name="appearances") as cursor:       # streamed: about two million rows
            cursor.itersize = 50000
            cursor.execute(APPEARANCES)
            appearances = [{"character_id": row[0], "issue_id": row[1], "is_flashback": row[2],
                            "is_origin": row[3], "is_death": row[4]} for row in cursor]
    return appearances, issues, characters, as_of, aliases


def write(data: dict, out: Path) -> None:
    """One issue per line, so a rebuild reads as a diff."""
    head = {name: value for name, value in data.items() if name != "issues"}
    lines = [json.dumps(entry, ensure_ascii=False, separators=(",", ":")) for entry in data["issues"]]
    text = json.dumps(head, ensure_ascii=False, indent=1)[:-2] + ',\n "issues": [\n' + ",\n".join(lines) + "\n ]\n}\n"
    json.loads(text)
    out.write_text(text, encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--gcd-url", required=True, help="the GCD copy; read only")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    from app.services import key_issues

    started = time.time()
    appearances, issues, characters, as_of, aliases = read(args.gcd_url)
    data = key_issues.build(appearances, issues, characters,
                            built_at=date.today().isoformat(), gcd_as_of=as_of, aliases=aliases)
    out = args.out or key_issues.DATA_FILE
    write(data, out)
    kinds = {kind: sum(1 for entry in data["issues"] for key in entry["keys"] if key["kind"] == kind) for kind in key_issues.KINDS}
    tiers = {name: sum(1 for entry in data["issues"] if min((key["tier"] for key in entry["keys"]), key=list(key_issues.TIERS).index) == name)
             for name in key_issues.TIERS}
    print(f"read {len(appearances):,} appearances, {len(issues):,} issues, {len(characters):,} characters, "
          f"{len(aliases):,} alias links in "
          f"{time.time() - started:.0f} s; GCD as of {as_of}")
    print(f"wrote {len(data['issues']):,} key issues to {out} ({out.stat().st_size:,} bytes): {kinds}; "
          f"{data['unclear_first_appearances']:,} first appearances unclear (two issues on one date)")
    print(f"issues by their highest tier: {tiers}")
    key_issues.use(data)
    for title, number, year in (("Amazing Fantasy", "15", 1962), ("Detective Comics", "27", 1939), ("The X-Men", "1", 1963),
                                ("The Amazing Spider-Man", "129", 1974), ("The New Mutants", "98", 1991)):
        print(f"  {title} #{number}: {key_issues.keys_for({'title': title, 'issue_number': number, 'year': year})}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.exit(main())
