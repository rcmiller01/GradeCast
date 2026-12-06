"""Market values from PriceCharting for comics in the collection (2026-11-14).

Robert's plan of 14 Nov, pinned by ``tests/test_market_values.py``:

- **Matching.** The owner picks the PriceCharting item that is their comic, from the closest comics
  (``rank``: same issue, closest series name, the plain edition first). A comic is matched without
  asking only when exactly one plain-edition item has the same title, issue and year (``sure_match``).
- **The value for a locked grade** (``bracket``). PriceCharting publishes prices at a ladder of
  grades (``LADDER``). The owner sees the published price at the nearest grade below theirs, the
  nearest grade above, and the average of the two; the average is the comic's value and the figure
  to chart. A published grade is its own price. At or below the lowest published grade (2.0) the
  price is set at that grade, and ``floored`` says so.
- **Who.** PriceCharting's licence is internal use only. Only accounts in ``PRICECHARTING_VIEWER_IDS``
  see values or can match, and only while ``PRICING_PROVIDER_KEY`` is set (``viewer``).
- **Where it is kept.** ``market_value_matches`` and ``market_value_readings``, named by source, never
  on the collection row (prices are off there: ``app/services/produced_prices.py``). Readings are
  append-only: the latest is the value, the rest its history. Everything is purged when the
  subscription ends (``scripts/purge_market_values.py``).

PriceCharting's API takes the key in the URL (``t=``), allows one call a second and refuses requests
without a User-Agent (403, found 14 Nov). The key is kept out of every log line and error message.
Nothing here commits (the route or script does), except the daily refresh, which commits each comic's reading.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from decimal import Decimal
from typing import Iterable, Optional

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.db_models import Collection, MarketValueMatch, MarketValueReading

logger = logging.getLogger(__name__)

SOURCE = "pricecharting"
BASE_URL = "https://www.pricecharting.com"
USER_AGENT = "GradeCast-collection/1.0"
MAX_CANDIDATES = 12

# PriceCharting's comics columns carry video-game names (their API documentation, read 14 Nov).
# Their 4.0, 6.0 and 8.0 columns are "4.0 or 4.5", "6.0 or 6.5", "8.0 or 8.5".
LADDER = (
    ("2.0", "condition-9-price"),
    ("3.0", "condition-13-price"),
    ("4.0", "cib-price"),
    ("5.0", "condition-14-price"),
    ("6.0", "new-price"),
    ("7.0", "condition-15-price"),
    ("8.0", "graded-price"),
    ("9.0", "condition-16-price"),
    ("9.2", "box-only-price"),
    ("9.4", "condition-17-price"),
    ("9.6", "condition-10-price"),
    ("9.8", "manual-only-price"),
    ("10.0", "bgs-10-price"),
)
UNGRADED = "loose-price"


class PriceChartingError(Exception):
    """PriceCharting could not be asked or did not answer. The message never carries the key."""


# --- who may see values --------------------------------------------------------------------------

def api_key() -> Optional[str]:
    return (os.getenv("PRICING_PROVIDER_KEY") or "").strip() or None


def viewer_ids() -> set:
    return {item.strip() for item in os.getenv("PRICECHARTING_VIEWER_IDS", "").split(",") if item.strip()}


def viewer(user: dict) -> bool:
    if not api_key():
        return False
    ids = viewer_ids()
    return any(user.get(name) in ids for name in ("sub", "user_id") if user.get(name))


# --- the grade ladder ----------------------------------------------------------------------------

def _cents(value) -> Optional[int]:
    try:
        cents = int(value)
    except (TypeError, ValueError):
        return None
    return cents if cents > 0 else None


def ladder_from_product(product: dict) -> dict:
    """``{"2.0": cents, ...}`` for every grade the product has a price at."""
    return {grade: cents for grade, key in LADDER if (cents := _cents(product.get(key))) is not None}


# Robert, 14 Nov: "if the grade is more than 1 point off from our grade i wouldn't list a price". Each side of the
# bracket counts only within this distance of the locked grade.
MAX_GRADE_GAP = Decimal("1.0")


def _published(prices: dict) -> list:
    return sorted(((Decimal(g), g, c) for g, c in (prices or {}).items() if _cents(c)), key=lambda x: x[0])


def bracket(prices: dict, grade) -> Optional[dict]:
    """The published prices either side of ``grade``, each within 1 point of it, and their average.

    One side alone (the other missing or more than 1 point away) is the value by itself (``one_side``). Below the
    lowest published grade, within 1 point, its price is used (``floored``). None without a grade, without prices,
    or with no published grade within 1 point (``nearest_published`` names the nearest).
    """
    if grade is None or not prices:
        return None
    grade = Decimal(str(grade))
    published = _published(prices)
    if not published:
        return None
    near = lambda p: abs(p[0] - grade) <= MAX_GRADE_GAP
    below = [p for p in published if p[0] <= grade and near(p)]
    above = [p for p in published if p[0] >= grade and near(p)]
    if not below and not above:
        return None
    floored = grade <= published[0][0]
    low = below[-1] if below else above[0]
    high = above[0] if above else low
    one_side = not floored and (not below or not above) and low[1] == high[1] and low[0] != grade
    average = (int(low[2]) + int(high[2]) + 1) // 2
    return {"low_grade": low[1], "low_cents": int(low[2]), "high_grade": high[1], "high_cents": int(high[2]),
            "average_cents": average, "floored": floored, "one_side": one_side,
            "exact": low[1] == high[1] and low[0] == grade}


def nearest_published(prices: dict, grade) -> Optional[str]:
    """The published grade nearest to ``grade`` (the lower on a tie), or None."""
    if grade is None:
        return None
    grade = Decimal(str(grade))
    published = _published(prices)
    return min(published, key=lambda p: (abs(p[0] - grade), p[0]))[1] if published else None


# --- reading PriceCharting's names, choosing the closest comics ----------------------------------

_NAME = re.compile(r"^(?P<series>.*?)(?:\s*\[(?P<edition>[^\]]+)\])?\s*#(?P<issue>\S+)(?:\s*\((?P<year>\d{4})\))?\s*$")


def parse_name(name: str):
    """``"Uncanny X-Men [Newsstand] #241 (1989)"`` -> ``("Uncanny X-Men", "Newsstand", "241", 1989)``."""
    found = _NAME.match(name or "")
    if not found:
        return (name or "").strip(), None, None, None
    year = found.group("year")
    return found.group("series").strip(), found.group("edition"), found.group("issue"), int(year) if year else None


def _norm(text: Optional[str]) -> str:
    words = re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split()
    if words and words[0] == "the":
        words = words[1:]
    return " ".join(words)


def _issue(text: Optional[str]) -> str:
    value = (text or "").strip().lstrip("#").lower()
    return value.lstrip("0") or value


def _is_comic(product: dict) -> bool:
    return (product.get("console-name") or "").startswith("Comic Books")


def rank(products: Iterable[dict], title: Optional[str], issue: Optional[str], year: Optional[int]) -> list:
    """The comics among ``products``, closest first: same issue, closest series name, same year, plain edition."""
    want_title, want_issue = _norm(title), _issue(issue)
    ranked = []
    for product in products:
        if not _is_comic(product):
            continue
        series, edition, number, published = parse_name(product.get("product-name", ""))
        name = _norm(series)
        # A cover reading splits or joins words ("THUNDER STRIKE" for Thunderstrike): compare without spaces too.
        same = name == want_title or name.replace(" ", "") == want_title.replace(" ", "")
        closeness = 0 if same else 1 if want_title and (want_title in name or name in want_title) else 2
        key = (0 if want_issue and _issue(number) == want_issue else 1, closeness,
               0 if year is None or published == year else 1, 0 if edition is None else 1, published or 9999)
        ranked.append((key, {"product_id": str(product.get("id")), "product_name": product.get("product-name"),
                             "series": series, "edition": edition, "issue": number, "year": published}))
    ranked.sort(key=lambda pair: pair[0])
    return [candidate for _key, candidate in ranked[:MAX_CANDIDATES]]


def sure_match(candidates: list, title: Optional[str], issue: Optional[str], year: Optional[int]) -> Optional[dict]:
    """The one plain-edition comic with the same title, issue and year; None if there is not exactly one."""
    if year is None:
        return None
    fits = [c for c in candidates if c["edition"] is None and c["year"] == year
            and _issue(c["issue"]) == _issue(issue) and _norm(c["series"]) == _norm(title)]
    return fits[0] if len(fits) == 1 else None


# --- covers --------------------------------------------------------------------------------------
# Robert, 14 Nov: "that should be an image search so the user can match the cover to their own. especially when
# we consider modern variants the image is going to be a big differentiator in price." The API carries no
# images; PriceCharting's search page shows each product's cover (60 px; the same image exists at 240 and 1600).

IMAGE_HOST = "https://storage.googleapis.com/images.pricecharting.com/"
COVER_SIZE = 240
_ROW = re.compile(r'data-product="(\d+)"(.*?)</tr>', re.S)
_IMAGE = re.compile(r'images\.pricecharting\.com/([0-9a-f]{64})/\d+\.jpg')
# Feature matches that survive a perspective fit. Measured 14 Nov on Robert's photos against PriceCharting's
# 240 px covers: the right cover 46-71, every other cover 6 or less. Same-art editions (newsstand, Jeweler)
# score alike (live X-Men #241: 71, 71, 51): every strong score is marked, and the owner tells them apart by the
# barcode box.
LIKENESS_STRONG = 20


def covers_from_search_page(html: str) -> dict:
    found = {}
    for product_id, row in _ROW.findall(html or ""):
        image = _IMAGE.search(row)
        if image and product_id not in found:
            found[product_id] = f"{IMAGE_HOST}{image.group(1)}/{COVER_SIZE}.jpg"
    return found


_PRODUCT_ID = re.compile(r'data-product-id="(\d+)"')


def cover_from_product_page(html: str) -> dict:
    """``{product_id: cover URL}`` from one product's page, or ``{}`` when it names no product or no cover."""
    product, image = _PRODUCT_ID.search(html or ""), _IMAGE.search(html or "")
    return {product.group(1): f"{IMAGE_HOST}{image.group(1)}/{COVER_SIZE}.jpg"} if product and image else {}


def _gray(data: bytes, longest: int):
    import io

    import numpy as np
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(data)) as image:
        image = ImageOps.exif_transpose(image).convert("L")
        image.thumbnail((longest, longest))
        return np.array(image)


def cover_likeness(photo: bytes, cover: bytes) -> int:
    """How surely ``cover`` is the cover in the owner's ``photo``: ORB feature matches that fit one perspective.

    0 when either image cannot be read. Background, a slight turn and lighting do not matter much; different art
    scores near 0.
    """
    try:
        import cv2
        import numpy as np

        mine, theirs = _gray(photo, 900), _gray(cover, 900)
        orb = cv2.ORB_create(nfeatures=1500)
        kp_mine, des_mine = orb.detectAndCompute(mine, None)
        kp_theirs, des_theirs = orb.detectAndCompute(theirs, None)
        if des_mine is None or des_theirs is None:
            return 0
        pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(des_mine, des_theirs, k=2)
        good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < 0.75 * p[1].distance]
        if len(good) < 8:
            return 0
        source = np.float32([kp_mine[g.queryIdx].pt for g in good])
        target = np.float32([kp_theirs[g.trainIdx].pt for g in good])
        _fit, inliers = cv2.findHomography(source, target, cv2.RANSAC, 5.0)
        return int(inliers.sum()) if inliers is not None else 0
    except Exception:            # an unreadable image is "not alike", never a failed search
        return 0


def front_photo(db: Session, item: Collection) -> Optional[bytes]:
    """The owner's current front photo of the captured comic behind this collection row, or None."""
    from app.models.db_models import CaptureAsset
    from app.services.capture_object_store import get_capture_object_store

    submission = (item.extra_data or {}).get("capture_submission_id") if isinstance(item.extra_data, dict) else None
    if not submission:
        return None
    asset = (db.query(CaptureAsset).filter_by(submission_id=submission, user_id=item.user_id, slot="front_flat",
                                              state="current").order_by(CaptureAsset.revision.desc()).first())
    if asset is None:
        return None
    try:
        return get_capture_object_store().read(asset.object_key)
    except Exception:
        logger.warning("front photo of comic %s could not be read", item.id)
        return None


def with_covers(db: Session, pc, item: Collection, candidates: list, query: str) -> tuple:
    """Each candidate's cover, and how alike it is to the owner's photo; the closest covers first.

    Returns ``(candidates, has_front_photo)``. A cover page or image that fails leaves that cover out, never
    the search.
    """
    try:
        covers = pc.covers(query)
    except PriceChartingError as error:
        logger.warning("PriceCharting covers: %s", error)
        covers = {}
    photo = front_photo(db, item)
    for candidate in candidates:
        candidate["image"] = covers.get(candidate["product_id"])
        candidate["likeness"] = None
        candidate["closest"] = False
        if photo is not None and candidate["image"]:
            try:
                candidate["likeness"] = int(cover_likeness(photo, pc.image(candidate["image"])))
            except PriceChartingError:
                pass
    scores = [c["likeness"] for c in candidates if c["likeness"] is not None]
    top = max(scores, default=0)
    if top >= LIKENESS_STRONG:
        for candidate in candidates:
            likeness = candidate["likeness"] or 0
            candidate["closest"] = likeness >= LIKENESS_STRONG
        order = {id(c): n for n, c in enumerate(candidates)}
        candidates = sorted(candidates, key=lambda c: (not c["closest"], -(c["likeness"] or 0) if c["closest"] else 0,
                                                       order[id(c)]))
    return candidates, photo is not None


# --- the client ----------------------------------------------------------------------------------

class _Redact(logging.Filter):
    """Takes the key out of log records from the HTTP libraries (httpx logs every request URL)."""

    def filter(self, record):
        key = api_key()
        secrets = {key} if key else set()
        secrets |= _CLIENT_KEYS
        if secrets:
            message = record.getMessage()
            for secret in secrets:
                message = message.replace(secret, "<key>")
            record.msg, record.args = message, None
        return True


_CLIENT_KEYS: set = set()
_REDACT = _Redact()
for _name in ("httpx", "httpcore", "httpcore.connection", "httpcore.http11", "httpcore.http2"):
    logging.getLogger(_name).addFilter(_REDACT)

_PACE = threading.Lock()
_last_call = [0.0]


class PriceChartingClient:
    """The two calls this needs: a text search and one product's prices. One call a second at most."""

    def __init__(self, key: str, transport: Optional[httpx.BaseTransport] = None, min_interval: float = 1.1):
        self._key, self._min_interval = key, min_interval
        _CLIENT_KEYS.add(key)
        self._http = httpx.Client(base_url=BASE_URL, transport=transport, timeout=15.0,
                                  headers={"User-Agent": USER_AGENT, "Accept": "application/json"})

    def _get(self, path: str, **params) -> dict:
        with _PACE:
            wait = self._min_interval - (time.monotonic() - _last_call[0])
            if wait > 0:
                time.sleep(wait)
            try:
                response = self._http.get(path, params={**params, "t": self._key})
            except httpx.HTTPError as error:
                raise PriceChartingError(f"PriceCharting could not be reached ({type(error).__name__})") from None
            finally:
                _last_call[0] = time.monotonic()
        if response.status_code != 200:
            logger.warning("PriceCharting %s answered %s", path, response.status_code)
            raise PriceChartingError(f"PriceCharting answered {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise PriceChartingError("PriceCharting did not answer with JSON") from None
        if body.get("status") != "success":
            raise PriceChartingError(f"PriceCharting refused: {str(body.get('error-message', ''))[:120]}")
        return body

    def search(self, query: str) -> list:
        return self._get("/api/products", q=query).get("products") or []

    def product(self, product_id: str) -> dict:
        return self._get("/api/product", id=product_id)

    def covers(self, query: str) -> dict:
        """``{product_id: cover URL}`` from PriceCharting's own search page (the API has no images).

        One page request, paced with the API calls; it carries no key. robots.txt allows the page.
        """
        with _PACE:
            wait = self._min_interval - (time.monotonic() - _last_call[0])
            if wait > 0:
                time.sleep(wait)
            try:
                response = self._http.get("/search-products", params={"q": query, "type": "prices"},
                                          headers={"Accept": "text/html"})
            except httpx.HTTPError as error:
                raise PriceChartingError(f"PriceCharting could not be reached ({type(error).__name__})") from None
            finally:
                _last_call[0] = time.monotonic()
        if response.status_code in (301, 302, 303, 307, 308):
            # One result: PriceCharting sends the search straight to that product's page (found 14 Nov).
            target = httpx.URL(response.headers.get("location", ""))
            if target.host != "www.pricecharting.com" or not target.path.startswith("/game/"):
                raise PriceChartingError(f"PriceCharting answered {response.status_code}")
            with _PACE:
                wait = self._min_interval - (time.monotonic() - _last_call[0])
                if wait > 0:
                    time.sleep(wait)
                try:
                    response = self._http.get(target.path, headers={"Accept": "text/html"})
                except httpx.HTTPError as error:
                    raise PriceChartingError(f"PriceCharting could not be reached ({type(error).__name__})") from None
                finally:
                    _last_call[0] = time.monotonic()
            if response.status_code != 200:
                raise PriceChartingError(f"PriceCharting answered {response.status_code}")
            return cover_from_product_page(response.text)
        if response.status_code != 200:
            raise PriceChartingError(f"PriceCharting answered {response.status_code}")
        return covers_from_search_page(response.text)

    def image(self, url: str) -> bytes:
        if not url.startswith(IMAGE_HOST):
            raise PriceChartingError("not a PriceCharting image")
        try:
            response = self._http.get(url, headers={"Accept": "image/*"})
        except httpx.HTTPError as error:
            raise PriceChartingError(f"cover could not be fetched ({type(error).__name__})") from None
        if response.status_code != 200 or len(response.content) > 2_000_000:
            raise PriceChartingError(f"cover answered {response.status_code}")
        return response.content


def client() -> PriceChartingClient:
    key = api_key()
    if not key:
        raise PriceChartingError("No PriceCharting key is set")
    return PriceChartingClient(key)


# --- what is kept --------------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _dollars(cents: Optional[int]) -> Optional[float]:
    return None if cents is None else round(cents / 100.0, 2)


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _grade_text(grade) -> Optional[str]:
    return None if grade is None else f"{Decimal(str(grade)):.1f}"


def match_row(db: Session, item: Collection) -> Optional[MarketValueMatch]:
    return db.query(MarketValueMatch).filter_by(user_id=item.user_id, collection_id=str(item.id), source=SOURCE).one_or_none()


def latest_reading(db: Session, match: MarketValueMatch) -> Optional[MarketValueReading]:
    return (db.query(MarketValueReading).filter_by(user_id=match.user_id, collection_id=match.collection_id,
                                                  source=match.source, product_id=match.product_id)
            .order_by(MarketValueReading.fetched_at.desc(), MarketValueReading.id.desc()).first())


def default_query(item: Collection) -> str:
    return " ".join(str(part) for part in (item.title, item.issue_number) if part)


def value_of(reading: Optional[MarketValueReading], grade) -> Optional[dict]:
    """The value at ``grade`` (the comic's locked grade now) from a stored reading."""
    if reading is None:
        return None
    got = bracket(reading.prices or {}, grade)
    if got is None:
        return None
    return {"source": SOURCE, "product_id": reading.product_id, "grade": _grade_text(grade),
            "low_grade": got["low_grade"], "low": _dollars(got["low_cents"]),
            "high_grade": got["high_grade"], "high": _dollars(got["high_cents"]),
            "average": _dollars(got["average_cents"]), "floored": got["floored"], "exact": got["exact"],
            "one_side": got["one_side"],
            "ungraded": _dollars(reading.ungraded_cents),
            "published_grades": [g for g, _key in LADDER if g in (reading.prices or {})],
            "fetched_at": _iso(reading.fetched_at)}


def no_price(reading: Optional[MarketValueReading], grade) -> Optional[dict]:
    """Why a matched comic with prices has no value: no published grade within 1 point of its locked grade."""
    if reading is None or grade is None or not reading.prices or bracket(reading.prices, grade) is not None:
        return None
    nearest = nearest_published(reading.prices, grade)
    return {"grade": _grade_text(grade), "nearest_grade": nearest} if nearest else None


HISTORY_DAYS = 365


def history(db: Session, item: Collection, product_id: Optional[str]) -> list:
    """The value over time for the chart (15 Nov): one point a day, the day's last reading, of ``product_id`` only,
    priced at the comic's locked grade now (so a grade change moves the whole line). Days with no price at that grade
    are left out. Dates are node-time days, as the 04:00 refresh runs on node time."""
    if not product_id or item.grade is None:
        return []
    from app.services.recently_deleted import node_timezone

    zone = node_timezone()
    readings = (db.query(MarketValueReading).filter_by(user_id=item.user_id, collection_id=str(item.id), source=SOURCE,
                                                       product_id=str(product_id))
                .order_by(MarketValueReading.fetched_at, MarketValueReading.id).all())
    by_day: dict = {}
    for reading in readings:
        if reading.fetched_at is None:
            continue
        by_day[_aware(reading.fetched_at).astimezone(zone).date().isoformat()] = reading
    points = []
    for day, reading in sorted(by_day.items()):
        got = bracket(reading.prices or {}, item.grade)
        if got is not None and got.get("average_cents") is not None:
            points.append({"date": day, "average": _dollars(got["average_cents"])})
    return points[-HISTORY_DAYS:]


def describe(db: Session, item: Collection) -> dict:
    """What the book page shows: the match and the value at the comic's locked grade."""
    row = match_row(db, item)
    match = {"state": "unmatched", "query": default_query(item), "candidates": [], "product_id": None,
             "product_name": None, "product_image": None, "matched_by": None, "searched_at": None,
             "has_front_photo": bool((item.extra_data or {}).get("capture_submission_id")
                                     if isinstance(item.extra_data, dict) else False)}
    value = None
    if row is not None:
        match.update(state=row.state, query=row.query or match["query"],
                     candidates=[{"image": None, "likeness": None, "closest": False, **c} for c in row.candidates or []],
                     product_id=row.product_id, product_name=row.product_name, matched_by=row.matched_by,
                     searched_at=_iso(row.searched_at))
        match["product_image"] = next((c.get("image") for c in row.candidates or []
                                       if c.get("product_id") == row.product_id), None)
        if row.state == "matched":
            reading = latest_reading(db, row)
            value = value_of(reading, item.grade)
            missing = None if value else no_price(reading, item.grade)
            return {"source": SOURCE, "match": match, "value": value, "no_price": missing,
                    "history": history(db, item, row.product_id)}
    return {"source": SOURCE, "match": match, "value": value, "no_price": None, "history": []}


class ComicUnavailable(Exception):
    """The owner deleted the comic while a pricing operation was in flight."""


def _lock_live_comic(db: Session, item: Collection) -> None:
    # After provider I/O, serialize the write with soft delete and permanent purge.
    live = db.query(Collection.id).filter_by(id=item.id, user_id=item.user_id, deleted_at=None)
    if live.with_for_update(read=True).first() is None:
        raise ComicUnavailable()


def search(db: Session, pc, item: Collection, query: Optional[str] = None) -> MarketValueMatch:
    """Ask for the closest comics and keep them. A comic already matched stays matched until a new pick."""
    query = (query or "").strip()[:200] or default_query(item)
    candidates = rank(pc.search(query), item.title, item.issue_number, item.year)
    candidates, _has_photo = with_covers(db, pc, item, candidates, query)
    _lock_live_comic(db, item)
    row = match_row(db, item)
    if row is None:
        row = MarketValueMatch(user_id=item.user_id, collection_id=str(item.id), source=SOURCE, state="candidates")
        db.add(row)
    row.query, row.candidates, row.searched_at = query, candidates, _now()
    if row.state != "matched":
        row.state = "candidates"
    db.flush()
    return row


def record_reading(db: Session, pc, item: Collection, product_id: str) -> MarketValueReading:
    product = pc.product(product_id)
    _lock_live_comic(db, item)
    prices = ladder_from_product(product)
    got = bracket(prices, item.grade) or {}
    reading = MarketValueReading(
        user_id=item.user_id, collection_id=str(item.id), source=SOURCE, product_id=str(product_id),
        prices=prices, ungraded_cents=_cents(product.get(UNGRADED)), grade=item.grade,
        low_grade=got.get("low_grade"), low_cents=got.get("low_cents"), high_grade=got.get("high_grade"),
        high_cents=got.get("high_cents"), average_cents=got.get("average_cents"), floored=bool(got.get("floored")),
        fetched_at=_now())
    db.add(reading)
    db.flush()
    return reading


class NotOffered(ValueError):
    """The pick was not among the comics the last search offered."""


def choose(db: Session, pc, item: Collection, product_id: Optional[str], matched_by: str = "owner") -> MarketValueMatch:
    """The owner's pick (or None: none of these is my comic). The pick's prices are fetched and kept."""
    row = match_row(db, item)
    if product_id is None:
        _lock_live_comic(db, item)
        if row is None:
            row = MarketValueMatch(user_id=item.user_id, collection_id=str(item.id), source=SOURCE)
            db.add(row)
        row.state, row.product_id, row.product_name, row.matched_by, row.matched_at = "no_match", None, None, matched_by, _now()
        db.flush()
        return row
    offered = {c["product_id"]: c for c in (row.candidates if row else None) or []}
    if str(product_id) not in offered:
        raise NotOffered(product_id)
    record_reading(db, pc, item, str(product_id))
    row.state, row.product_id = "matched", str(product_id)
    row.product_name, row.matched_by, row.matched_at = offered[str(product_id)]["product_name"], matched_by, _now()
    db.flush()
    return row


def refresh(db: Session, pc, item: Collection) -> Optional[MarketValueReading]:
    row = match_row(db, item)
    if row is None or row.state != "matched":
        return None
    return record_reading(db, pc, item, row.product_id)


def values_for(db: Session, user_id: str) -> tuple:
    """``({collection_id: value}, {collection_id: no_price})`` for the account's matched comics (the list's column)."""
    rows = db.query(MarketValueMatch).filter_by(user_id=user_id, source=SOURCE, state="matched").all()
    if not rows:
        return {}, {}
    items = {str(item.id): item for item in
             db.query(Collection).filter(Collection.user_id == user_id, Collection.id.in_([r.collection_id for r in rows]))}
    values, missing = {}, {}
    for row in rows:
        item = items.get(row.collection_id)
        if item is None:
            continue
        reading = latest_reading(db, row)
        value = value_of(reading, item.grade)
        if value is not None:
            values[row.collection_id] = value
        elif (why := no_price(reading, item.grade)) is not None:
            missing[row.collection_id] = why
    return values, missing


# --- naming the comic from the pick, through the GCD copy ---------------------------------------------
# Robert, 14 Nov: "should we update the comic name after matching? that would give us more data to work with and
# we'd have an exact match" / "yes, build it with the GCD lookup". The pick's series, issue, year and edition find
# the issue in the Grand Comics Database copy (CC BY-SA 4.0). GCD's name and id are recorded as the owner's
# correction (capture_identity.correct; the cover reading stays as evidence). PriceCharting's own name is never
# written to the comic: their data is purged with the subscription.

def gcd_rows(series: str, issue: str) -> list:
    """Issues numbered ``issue`` in series whose name contains ``series`` (read only, 5 s at most)."""
    from contextlib import closing

    import psycopg2
    from psycopg2.extensions import parse_dsn
    from psycopg2.extras import RealDictCursor

    from app.services.gcd_lookup import GCD_DB_CONFIG

    config = parse_dsn(os.environ["GCD_DATABASE_URL"]) if os.getenv("GCD_DATABASE_URL") else dict(GCD_DB_CONFIG)
    config.update(connect_timeout=3, options="-c statement_timeout=5000 -c default_transaction_read_only=on")
    words = re.sub(r"^the\s+", "", (series or "").strip(), flags=re.I)
    literal = words.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    sql = """SELECT i.id, s.name AS series_name, i.number, i.key_date, i.publication_date, i.variant_name,
                    i.variant_of_id, p.name AS publisher
             FROM gcd_series s JOIN gcd_issue i ON i.series_id = s.id
             LEFT JOIN gcd_publisher p ON p.id = s.publisher_id
             WHERE s.name ILIKE %s AND i.number = %s LIMIT 200"""
    with closing(psycopg2.connect(**config)) as connection:
        with connection.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(sql, [f"%{literal}%", (issue or "").strip()])
            return [dict(row) for row in cursor.fetchall()]


def _gcd_year(row: dict) -> Optional[int]:
    for text in (row.get("key_date"), row.get("publication_date")):
        found = re.search(r"(1[89]\d\d|20\d\d)", str(text or ""))
        if found:
            return int(found.group(1))
    return None


def gcd_issue_for(rows: list, series: str, edition: Optional[str], issue: Optional[str], year: Optional[int]) -> Optional[dict]:
    """The one GCD issue the pick is, or None. Same series name (a leading "The" aside), same number, same year when
    the pick has one; the edition picks GCD's variant of that name, else the base issue with the edition kept."""
    same = [r for r in rows if _norm(r.get("series_name")) == _norm(series) and _issue(r.get("number")) == _issue(issue)]
    if year is not None:
        same = [r for r in same if _gcd_year(r) == year]
    base = [r for r in same if not r.get("variant_of_id")]
    note = None
    if edition:
        named = [r for r in same if edition.lower() in str(r.get("variant_name") or "").lower()]
        if named:
            base = named
        else:
            note = edition
    if len(base) != 1:
        return None
    row = base[0]
    return {"gcd_issue_id": int(row["id"]), "title": row["series_name"], "issue_number": str(row["number"]),
            "publisher": row.get("publisher") or None, "year": _gcd_year(row),
            "variant_name": (row.get("variant_name") or None), "edition_note": note}


def _submission_of(db: Session, item: Collection):
    from app.models.db_models import CaptureSubmission

    submission = (item.extra_data or {}).get("capture_submission_id") if isinstance(item.extra_data, dict) else None
    if not submission:
        return None
    return db.query(CaptureSubmission).filter_by(id=submission, user_id=item.user_id).one_or_none()


def name_from_pick(db: Session, item: Collection, row: MarketValueMatch) -> dict:
    """Name the comic after the owner's pick, from GCD. ``state``: named, not_found or unavailable. Never commits."""
    picked = next((c for c in row.candidates or [] if c.get("product_id") == row.product_id), None)
    if row.state != "matched" or picked is None:
        return {"state": "not_found"}
    try:
        rows = gcd_rows(picked.get("series") or "", picked.get("issue") or "")
    except Exception as error:
        logger.warning("GCD lookup for comic %s: %s", item.id, type(error).__name__)
        return {"state": "unavailable"}
    found = gcd_issue_for(rows, picked.get("series") or "", picked.get("edition"), picked.get("issue"), picked.get("year"))
    if found is None:
        return {"state": "not_found"}
    edition = found["edition_note"] or found["variant_name"]
    submission = _submission_of(db, item)
    if submission is not None:
        from app.services import capture_identity

        capture_identity.correct(db, submission, title=found["title"], issue_number=found["issue_number"],
                                 publisher=found["publisher"], year=found["year"], gcd_issue_id=found["gcd_issue_id"])
    item.title, item.issue_number, item.publisher = found["title"], found["issue_number"], found["publisher"]
    item.year, item.gcd_issue_id, item.variant = found["year"], found["gcd_issue_id"], edition
    db.flush()
    return {"state": "named", "gcd_issue_id": found["gcd_issue_id"], "title": found["title"],
            "issue_number": found["issue_number"], "publisher": found["publisher"], "year": found["year"], "edition": edition}


def name_matched(db: Session, user_ids: Iterable[str]) -> dict:
    """Name every matched comic of the accounts that has no GCD issue yet (the one-off for picks made before)."""
    done = {"named": 0, "not_found": 0, "unavailable": 0, "already": 0}
    rows = db.query(MarketValueMatch).filter(MarketValueMatch.user_id.in_(list(user_ids)),
                                             MarketValueMatch.source == SOURCE, MarketValueMatch.state == "matched").all()
    for row in rows:
        item = db.query(Collection).filter(Collection.id == row.collection_id, Collection.user_id == row.user_id).one_or_none()
        if item is None:
            continue
        if item.gcd_issue_id is not None:
            done["already"] += 1
            continue
        done[name_from_pick(db, item, row)["state"]] += 1
    return done


def backfill(db: Session, pc, user_ids: Iterable[str], refresh_matched: bool = False, search_again: bool = False) -> dict:
    """Search every graded comic the accounts own that has not been searched; match the sure ones.

    With ``refresh_matched``, fetch new prices for comics already matched. With ``search_again``, comics still
    waiting for the owner's pick are searched again with their last words (to pick up covers). A comic PriceCharting could
    not answer for is counted and left for the next run.
    """
    done = {"searched": 0, "matched": 0, "refreshed": 0, "failed": 0}
    items = (db.query(Collection).filter(Collection.user_id.in_(list(user_ids)), Collection.state == "owned",
                                         Collection.grade.isnot(None)).order_by(Collection.created_at).all())
    for item in items:
        row = match_row(db, item)
        try:
            if row is None:
                row = search(db, pc, item)
                done["searched"] += 1
                sure = sure_match(row.candidates or [], item.title, item.issue_number, item.year)
                if sure is not None:
                    name_from_pick(db, item, choose(db, pc, item, sure["product_id"], matched_by="auto"))
                    done["matched"] += 1
            elif search_again and row.state == "candidates":
                search(db, pc, item, row.query)
                done["searched"] += 1
            elif refresh_matched and row.state == "matched":
                refresh(db, pc, item)
                done["refreshed"] += 1
        except ComicUnavailable:
            continue
        except PriceChartingError as error:
            logger.warning("market value backfill: %s for comic %s", error, item.id)
            done["failed"] += 1
    return done


# --- the daily refresh (15 Nov) ------------------------------------------------------------------
# Robert, 15 Nov: "now do the pricecharting daily refresh". Once a day the API reads today's prices for every matched
# comic of the listed accounts, so the readings table gathers a value a day for the chart. A comic already read today
# (node time; by the owner's button, a pick or an earlier run) is left alone: the start-up catch-up after a restart and
# the 04:00 run cannot spend a second call on it that day. (Until 15 Nov evening the rule was "read in the last 20
# hours", which made the 04:00 run skip comics read the evening before.) At one call a second, 100 comics take under two
# minutes.

REFRESH_JOB_ID = "pricecharting_daily_refresh"


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


_sqlite_refresh_lock = threading.Lock()


@contextmanager
def _daily_refresh_turn(db: Session, match_id: str):
    postgres = db.get_bind().dialect.name == "postgresql"
    # Production workers coordinate in PostgreSQL. SQLite test nodes run both jobs in one process.
    with nullcontext() if postgres else _sqlite_refresh_lock:
        try:
            if postgres:
                # The match ID identifies one owner's comic and price source across edition changes.
                db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                           {"key": f"{REFRESH_JOB_ID}:{match_id}"})
            yield
            db.commit()
        except BaseException:
            db.rollback()
            raise


def daily_refresh(db: Session, pc, user_ids: Iterable[str], now: Optional[datetime] = None) -> dict:
    """Read today's prices for each matched comic of the accounts not yet read today (node time). Commits per comic."""
    from app.services.recently_deleted import node_timezone

    done = {"refreshed": 0, "fresh": 0, "failed": 0}
    zone = node_timezone()
    matches = db.query(MarketValueMatch).filter(MarketValueMatch.user_id.in_(list(user_ids)),
                                                MarketValueMatch.source == SOURCE, MarketValueMatch.state == "matched")
    ids = matches.with_entities(MarketValueMatch.id).order_by(MarketValueMatch.id).all()
    for (match_id,) in ids:
        try:
            with _daily_refresh_turn(db, match_id):
                row = matches.filter_by(id=match_id).populate_existing().one_or_none()
                if row is None:
                    continue
                item = db.query(Collection).filter_by(id=row.collection_id, user_id=row.user_id).one_or_none()
                if item is None:
                    continue
                last = latest_reading(db, row)
                today = _aware(now or _now()).astimezone(zone).date()
                if last and last.fetched_at and _aware(last.fetched_at).astimezone(zone).date() == today:
                    done["fresh"] += 1
                    continue
                record_reading(db, pc, item, row.product_id)
            done["refreshed"] += 1
        except ComicUnavailable:
            continue
        except PriceChartingError as error:
            logger.warning("market value daily refresh: %s for match %s", error, match_id)
            done["failed"] += 1
    return done


def run_daily_refresh() -> Optional[dict]:
    """The scheduled run: every listed account, with the API's key. None when there is no key or no listed account."""
    viewers = sorted(viewer_ids())
    if not viewers or not api_key():
        return None
    from app.core.database import get_session_factory

    with get_session_factory()() as db:
        done = daily_refresh(db, client(), viewers)
    logger.info("[market-values] daily refresh: %s accounts=%d", " ".join(f"{k}={v}" for k, v in done.items()), len(viewers))
    return done


def register_refresh_job(scheduler):
    """Daily at 04:00 node time, an hour after the Recently deleted purge. Coalesced, with an hour of grace."""
    from apscheduler.triggers.cron import CronTrigger

    from app.services.recently_deleted import node_timezone

    return scheduler.add_job(run_daily_refresh, CronTrigger(hour=4, minute=0, timezone=node_timezone()), id=REFRESH_JOB_ID,
                             replace_existing=True, coalesce=True, misfire_grace_time=3600)


_refresh_scheduler = None


async def start_refresh_scheduler():
    """Start the daily job and run a catch-up now (the API may have been off at 04:00)."""
    global _refresh_scheduler
    import asyncio

    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    from app.services.recently_deleted import node_timezone

    _refresh_scheduler = AsyncIOScheduler(timezone=node_timezone())
    register_refresh_job(_refresh_scheduler)
    _refresh_scheduler.start()
    # In the background: at one call a second the catch-up must not hold up the API's start.
    def catch_up():
        try:
            run_daily_refresh()
        except Exception:
            logger.exception("[market-values] start-up catch-up refresh failed")
    _refresh_scheduler._catch_up = asyncio.get_running_loop().run_in_executor(None, catch_up)
    return _refresh_scheduler


async def stop_refresh_scheduler() -> None:
    global _refresh_scheduler
    if _refresh_scheduler is not None:
        _refresh_scheduler.shutdown(wait=False)
        _refresh_scheduler = None
