#!/usr/bin/env python3
"""Collect small, GCD-linked CGC or CBCS population-report batches.

This collector intentionally stores aggregate census rows only. It does not
collect CBCS serial-level listings or grader notes. Ambiguous external matches
are reported and skipped rather than attached to the wrong GCD issue.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable

import psycopg2
from psycopg2.extras import Json


CGC_API_BASE = "https://production.api.aws.ccg-ops.com/api"
CBCS_API_BASE = "https://api.cbcscomics.com"
DEFAULT_COMIC_DB = "postgresql://dev:devpassword@localhost:5434/comic_grader"
DEFAULT_GCD_DB = "postgresql://dev:devpassword@localhost:5434/gcd"
USER_AGENT = "ComicGrader-Census/1.0 (+local aggregate collector)"

CGC_GRADES = (
    "0_5", "1_0", "1_5", "1_8", "2_0", "2_5", "3_0", "3_5",
    "4_0", "4_5", "5_0", "5_5", "6_0", "6_5", "7_0", "7_5",
    "8_0", "8_5", "9_0", "9_2", "9_4", "9_6", "9_8", "9_9", "10_0",
)
CBCS_GRADES = ("0_1", "0_3", *CGC_GRADES)


@dataclass(frozen=True)
class GCDIssue:
    gcd_issue_id: int
    title: str
    issue_number: str
    variant: str
    publication_year: int | None
    series_year: int | None
    publisher: str


class JsonClient:
    def __init__(self, delay: float = 0.5, retries: int = 3) -> None:
        self.delay = delay
        self.retries = retries

    def request(
        self,
        url: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        form: dict[str, str] | None = None,
    ) -> Any:
        request_headers = {"User-Agent": USER_AGENT, **(headers or {})}
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        elif form is not None:
            data = urllib.parse.urlencode(form).encode("utf-8")
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"

        for attempt in range(self.retries):
            try:
                req = urllib.request.Request(
                    url, data=data, headers=request_headers, method=method
                )
                with urllib.request.urlopen(req, timeout=30) as response:
                    body = response.read().decode("utf-8", "replace")
                return json.loads(body) if body else None
            except urllib.error.HTTPError as exc:
                if exc.code not in {429, 500, 502, 503, 504} or attempt + 1 == self.retries:
                    raise
                time.sleep(min(30, 2 ** attempt * 3))
            except (TimeoutError, urllib.error.URLError):
                if attempt + 1 == self.retries:
                    raise
                time.sleep(min(30, 2 ** attempt * 2))
            finally:
                time.sleep(self.delay)
        raise RuntimeError("request retry loop exhausted")


def normalized_text(value: Any) -> str:
    text = re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()
    text = re.sub(r"^the\s+", "", text)
    return re.sub(r"\s+", " ", text)


def normalized_variant(value: Any) -> str:
    text = normalized_text(value)
    return "" if text in {"", "regular", "regular edition", "standard edition"} else text


def normalized_issue(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "").lower().lstrip("#"))


def source_key(*parts: Any) -> str:
    canonical = "\x1f".join(normalized_text(part) for part in parts)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def int_value(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def year_value(value: Any) -> int | None:
    match = re.search(r"(?:18|19|20)\d{2}", str(value or ""))
    return int(match.group(0)) if match else None


def publisher_matches(left: Any, right: Any) -> bool:
    def compact(value: Any) -> str:
        text = normalized_text(value)
        aliases = {
            "dc comics": "dc",
            "marvel comics": "marvel",
            "st john publication": "st john",
            "david mckay publishing": "david mckay",
        }
        return aliases.get(text, text.removesuffix(" comics"))

    return not compact(left) or not compact(right) or compact(left) == compact(right)


def choose_cgc_search_match(issue: GCDIssue, rows: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    matches = [
        row for row in rows
        if normalized_text(row.get("title")) == normalized_text(issue.title)
        and normalized_issue(row.get("issueNumber")) == normalized_issue(issue.issue_number)
        and publisher_matches(row.get("publisher"), issue.publisher)
        and (
            issue.publication_year is None
            or year_value(row.get("numericYear") or row.get("issueDate"))
            == issue.publication_year
        )
        and normalized_variant(row.get("variant")) == normalized_variant(issue.variant)
    ]
    return matches[0] if len(matches) == 1 else None


def choose_cgc_subcategory(publisher: Any, rows: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    rows = list(rows)
    direct = next((row for row in rows if publisher_matches(row.get("name"), publisher)), None)
    if direct:
        return direct
    # CGC groups publishers outside its short named-publisher list under this
    # explicit bucket. Title-group and master-ID checks remain exact afterward.
    return next(
        (row for row in rows if normalized_text(row.get("name")) == "all other publishers"),
        None,
    )


def cgc_groups_url(subcategory_id: int, title: str, page: int) -> str:
    query = urllib.parse.urlencode(
        {
            "researchSubcategoryID": subcategory_id,
            "page": page,
            "keywords": title,
        }
    )
    return f"{CGC_API_BASE}/comics/research/comics/groups?{query}"


def choose_cbcs_search_match(issue: GCDIssue, rows: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    matches = [
        row for row in rows
        if normalized_text(row.get("Title")) == normalized_text(issue.title)
        and normalized_issue(row.get("Issue")) == normalized_issue(issue.issue_number)
        and publisher_matches(row.get("Publisher"), issue.publisher)
        and (issue.publication_year is None or year_value(row.get("Year")) == issue.publication_year)
        and normalized_variant(row.get("VariantGrouped")) == normalized_variant(issue.variant)
    ]
    return matches[0] if len(matches) == 1 else None


def cbcs_search_titles(title: str) -> list[str]:
    """Return only API spelling variants that preserve the canonical title."""
    without_article = re.sub(r"(?i)^the\s+", "", title).strip()
    return list(dict.fromkeys(value for value in (title.strip(), without_article) if value))


def daily_cohort(issues: Iterable[GCDIssue], batch_size: int, today: date | None = None) -> list[GCDIssue]:
    """Rotate every eligible collection issue, independent of match success."""
    by_id = {issue.gcd_issue_id: issue for issue in issues}
    ordered_ids = sorted(by_id)
    if not ordered_ids:
        return []
    day = today or date.today()
    offset = (day.toordinal() * batch_size) % len(ordered_ids)
    rotated_ids = ordered_ids[offset:] + ordered_ids[:offset]
    return [by_id[gcd_issue_id] for gcd_issue_id in rotated_ids[:batch_size]]


def load_batch(comic_conn: Any, gcd_conn: Any, provider: str, batch_size: int) -> list[GCDIssue]:
    if provider not in {"cgc", "cbcs"}:
        raise ValueError("provider must be cgc or cbcs")
    with comic_conn.cursor() as cur:
        cur.execute(
            """
            SELECT gcd_issue_id, min(created_at) AS first_seen
            FROM collections
            WHERE gcd_issue_id IS NOT NULL
            GROUP BY gcd_issue_id
            """
        )
        collection_ids = {int(row[0]): row[1] for row in cur.fetchall()}
    if not collection_ids:
        return []

    with gcd_conn.cursor() as cur:
        for table in ("cgc_census_data", "cbcs_census_data"):
            cur.execute(f"SELECT to_regclass('public.{table}')")
            if cur.fetchone()[0] is None:
                raise RuntimeError(f"missing {table}; apply scripts/migrations/008_create_census_tables.sql")
        cur.execute(
            """
            SELECT i.id, s.name, i.number, i.variant_name, i.publication_date,
                   s.year_began, coalesce(p.name, '')
            FROM gcd_issue i
            JOIN gcd_series s ON s.id = i.series_id
            LEFT JOIN gcd_publisher p ON p.id = s.publisher_id
            WHERE i.id = ANY(%s) AND i.deleted = 0 AND s.deleted = 0
            """,
            (list(collection_ids),),
        )
        issues = [
            GCDIssue(
                gcd_issue_id=int(row[0]), title=row[1], issue_number=row[2],
                variant=row[3] or "", publication_year=year_value(row[4]),
                series_year=int(row[5]) if row[5] else None, publisher=row[6],
            )
            for row in cur.fetchall()
        ]

    # Missing rows cannot encode whether a provider was never attempted or was
    # already attempted without a match. Rotate the complete eligible set so
    # known misses cannot permanently monopolize the bounded daily queue.
    return daily_cohort(issues, batch_size)


def cgc_upsert(conn: Any, issue: GCDIssue, item: dict[str, Any], group_id: int, publisher: str, updated: Any) -> None:
    values: dict[str, Any] = {
        "gcd_issue_id": issue.gcd_issue_id,
        "source_record_key": source_key(item.get("masterID"), item.get("variant"), item.get("labelCategory"), item.get("gradeCategory")),
        "cgc_group_id": group_id,
        "cgc_master_id": str(item.get("masterID") or ""),
        "cgc_population_id": item.get("populationID"),
        "cgc_reference_id": item.get("comicReferenceID"),
        "title": item.get("title") or issue.title,
        "issue_number": item.get("issueNumber"),
        "issue_date": item.get("issueDate"),
        "publication_year": year_value(item.get("issueDate")),
        "publisher": publisher,
        "variant": item.get("variant") or "",
        "grade_category": item.get("gradeCategory") or "",
        "label_category": item.get("labelCategory") or "",
        "population_total": int_value(item.get("population_Total")),
        "population_cvr": int_value(item.get("population_CVR")),
        "population_pg": int_value(item.get("population_PG")),
        "population_ng": int_value(item.get("population_NG")),
        "source_updated_at": updated,
        "raw_payload": Json(item),
    }
    values.update({f"grade_{grade}": int_value(item.get(f"population_{grade}")) for grade in CGC_GRADES})
    columns = list(values)
    updates = [column for column in columns if column not in {"gcd_issue_id", "source_record_key"}]
    sql = f"""
        INSERT INTO cgc_census_data ({', '.join(columns)})
        VALUES ({', '.join('%s' for _ in columns)})
        ON CONFLICT (gcd_issue_id, source_record_key) DO UPDATE SET
          {', '.join(f'{column} = EXCLUDED.{column}' for column in updates)}, fetched_at = now()
    """
    with conn.cursor() as cur:
        cur.execute(sql, [values[column] for column in columns])


def cbcs_upsert(conn: Any, issue: GCDIssue, row: dict[str, Any], detail: dict[str, Any]) -> None:
    detail_rows = ((detail or {}).get("result") or {}).get("Rows") or {}
    values: dict[str, Any] = {
        "gcd_issue_id": issue.gcd_issue_id,
        "source_record_key": source_key(row.get("Title"), row.get("Publisher"), row.get("Issue"), row.get("Year"), row.get("VariantGrouped")),
        "title": row.get("Title") or issue.title,
        "issue_number": row.get("Issue"),
        "publication_year": year_value(row.get("Year")),
        "publisher": row.get("Publisher"),
        "variant": row.get("VariantGrouped") or "",
        "art_story_cover": row.get("ArtStoryCover"),
        "key_comments": row.get("KeyComments"),
        "total_graded": int_value(row.get("TotalGradedComicsCount")),
        "altered_count": int_value(row.get("AlteredCount")),
        "artwork_count": int_value(row.get("ArtworkCount")),
        "signed_status": Json(detail_rows.get("SignedStatus") or {}),
        "alteration_detail": Json(detail_rows.get("TotalAltered") or {}),
        "raw_payload": Json(row),
    }
    values.update({f"grade_{grade}": int_value(row.get(f"Graded_{grade.replace('_', '_Point_')}")) for grade in CBCS_GRADES})
    columns = list(values)
    updates = [column for column in columns if column not in {"gcd_issue_id", "source_record_key"}]
    sql = f"""
        INSERT INTO cbcs_census_data ({', '.join(columns)})
        VALUES ({', '.join('%s' for _ in columns)})
        ON CONFLICT (gcd_issue_id, source_record_key) DO UPDATE SET
          {', '.join(f'{column} = EXCLUDED.{column}' for column in updates)}, fetched_at = now()
    """
    with conn.cursor() as cur:
        cur.execute(sql, [values[column] for column in columns])


def cbcs_token(client: JsonClient) -> str:
    access_token = os.getenv("CBCS_ACCESS_TOKEN")
    if access_token:
        return access_token
    client_id = os.getenv("CBCS_CLIENT_ID", "cbcs-public-prod")
    refresh_token = os.getenv("CBCS_REFRESH_TOKEN")
    if refresh_token:
        payload = {"client_id": client_id, "grant_type": "refresh_token", "refresh_token": refresh_token}
    else:
        username = os.getenv("CBCS_USERNAME") or keychain_secret(
            os.getenv("CBCS_KEYCHAIN_USERNAME_SERVICE", "comic-grader-cbcs-username")
        )
        password = os.getenv("CBCS_PASSWORD") or keychain_secret(
            os.getenv("CBCS_KEYCHAIN_PASSWORD_SERVICE", "comic-grader-cbcs-password")
        )
        if not username or not password:
            raise RuntimeError(
                "CBCS auth requires a token, environment credentials, or the "
                "comic-grader-cbcs username/password Keychain entries"
            )
        payload = {"client_id": client_id, "grant_type": "password", "username": username, "password": password}
    response = client.request(f"{CBCS_API_BASE}/token", method="POST", form=payload)
    token = (response or {}).get("access_token")
    if not token:
        raise RuntimeError("CBCS authentication succeeded without an access token")
    return token


def keychain_secret(service: str) -> str | None:
    """Read one collector secret from macOS Keychain without logging it."""
    if sys.platform != "darwin":
        return None
    result = subprocess.run(
        [
            "/usr/bin/security",
            "find-generic-password",
            "-a",
            "collector",
            "-s",
            service,
            "-w",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout.rstrip("\r\n") or None


def collect_cbcs(conn: Any, issue: GCDIssue, client: JsonClient, token: str, dry_run: bool) -> int:
    headers = {"Authorization": f"Bearer {token}"}
    rows: list[dict[str, Any]] = []
    for search_title in cbcs_search_titles(issue.title):
        payload = {
            "Page": 1, "Size": 50, "RequestTitle": search_title, "SearchPattern": "exact",
            "Publisher": issue.publisher, "IssueNumber": issue.issue_number,
            "Year": issue.publication_year or "",
            "Variant": "" if not normalized_variant(issue.variant) else issue.variant,
            "ArtStoryCover": "", "KeyComments": "",
        }
        response = client.request(f"{CBCS_API_BASE}/api/popreport/search", method="POST", payload=payload, headers=headers)
        rows = ((response or {}).get("result") or {}).get("Rows") or []
        if rows:
            break
    match = choose_cbcs_search_match(issue, rows)
    if match is None:
        raise LookupError(f"CBCS match was missing or ambiguous ({len(rows)} candidates)")
    detail_payload = {
        "RequestTitle": match.get("Title"), "Publisher": match.get("Publisher") or "",
        "IssueNumber": match.get("Issue") or "", "Year": match.get("Year") or "",
        "Variant": match.get("VariantGrouped") or "", "ArtStoryCover": match.get("ArtStoryCover") or "",
        "KeyComments": match.get("KeyComments") or "",
    }
    detail = client.request(f"{CBCS_API_BASE}/api/popreport/detail", method="POST", payload=detail_payload, headers=headers)
    if not dry_run:
        cbcs_upsert(conn, issue, match, detail or {})
    return 1


def collect_cgc(conn: Any, issue: GCDIssue, client: JsonClient, dry_run: bool) -> int:
    query = urllib.parse.urlencode({
        "searchString": f"{issue.title} {issue.issue_number}",
        "collectibleTypeCodes": "C", "hasPopulation": "true",
    })
    search_rows = client.request(f"{CGC_API_BASE}/search/comic/?{query}") or []
    match = choose_cgc_search_match(issue, search_rows)
    if match is None:
        raise LookupError(f"CGC match was missing or ambiguous ({len(search_rows)} candidates)")

    subcategories = client.request(f"{CGC_API_BASE}/comics/research/comics/subcategories/?researchCategoryID=1") or []
    subcategory = choose_cgc_subcategory(match.get("publisher"), subcategories)
    if subcategory is None:
        raise LookupError("CGC publisher subcategory not found")
    group_id: int | None = None
    page = 1
    while group_id is None:
        group_data = client.request(
            cgc_groups_url(int(subcategory["researchSubcategoryID"]), str(match.get("title") or issue.title), page)
        ) or {}
        group = next((row for row in group_data.get("Items", []) if normalized_text(row.get("displayName")) == normalized_text(match.get("title"))), None)
        if group:
            group_id = int(group["researchGroupID"])
            break
        if page * int(group_data.get("PageSize") or 50) >= int(group_data.get("TotalCount") or 0):
            break
        page += 1
    if group_id is None:
        raise LookupError("CGC title group not found")

    update_data = client.request(f"{CGC_API_BASE}/comics/research/comics/population/update-time/") or {}
    written = 0
    page = 1
    while True:
        population = client.request(f"{CGC_API_BASE}/comics/research/comics/population?researchGroupID={group_id}&page={page}") or {}
        matched_items = [item for item in population.get("Items", []) if str(item.get("masterID")) == str(match.get("masterID"))]
        for item in matched_items:
            if not dry_run:
                cgc_upsert(conn, issue, item, group_id, match.get("publisher") or issue.publisher, update_data.get("updateTime"))
            written += 1
        if not population.get("ShowNextPage"):
            break
        page += 1
    if written == 0:
        raise LookupError("CGC population group did not contain the matched master ID")
    return written


def run(provider: str, batch_size: int, dry_run: bool = False) -> dict[str, Any]:
    if not 1 <= batch_size <= 20:
        raise ValueError("batch size must be between 1 and 20")
    comic_url = os.getenv("DATABASE_URL", DEFAULT_COMIC_DB)
    gcd_url = os.getenv("GCD_DATABASE_URL", DEFAULT_GCD_DB)
    client = JsonClient(delay=float(os.getenv("CENSUS_REQUEST_DELAY_SECONDS", "0.5")))
    summary: dict[str, Any] = {"provider": provider, "requested": batch_size, "processed": 0, "rows": 0, "skipped": []}
    with psycopg2.connect(comic_url) as comic_conn, psycopg2.connect(gcd_url) as gcd_conn:
        issues = load_batch(comic_conn, gcd_conn, provider, batch_size)
        token = cbcs_token(client) if provider == "cbcs" and issues else ""
        for issue in issues:
            try:
                rows = collect_cgc(gcd_conn, issue, client, dry_run) if provider == "cgc" else collect_cbcs(gcd_conn, issue, client, token, dry_run)
                if dry_run:
                    gcd_conn.rollback()
                else:
                    gcd_conn.commit()
                summary["processed"] += 1
                summary["rows"] += rows
            except Exception as exc:
                gcd_conn.rollback()
                summary["skipped"].append({"gcd_issue_id": issue.gcd_issue_id, "reason": str(exc)})
    summary["dry_run"] = dry_run
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("cgc", "cbcs"), required=True)
    parser.add_argument("--batch-size", type=int, default=10, help="GCD issues per run (1-20; default 10)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.provider, args.batch_size, args.dry_run), indent=2, default=str))
        return 0
    except Exception as exc:
        print(json.dumps({"provider": args.provider, "fatal_error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
