"""
Clean Cover Diff Service — Stage 3 of the Premium Pipeline.

Compares a user's comic scan against a known-good clean reference cover
to detect objective pixel-level differences that indicate physical defects.

This service wraps the core diff logic from scripts/clean_cover_diff.py
and adds production features:
  - Clean cover sourcing: S3 cache -> GCD Postgres -> CoverBrowser CDN
  - Async-compatible API
  - Graceful degradation when no clean cover is available
  - Integration with the premium pipeline's coordinate space

What it catches that YOLO/VLM miss:
  - Chips and paper loss (pixels present in clean, absent in scan)
  - Color breaks at fold lines (color shift relative to clean)
  - Soiling/sun fading (gradual color deviation from original)
  - Stamps/writing not in the original art
"""

import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import re
import shutil
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote

import httpx
from PIL import Image

from app.services.reference_fetch_policy import external_reference_fetch_enabled

logger = logging.getLogger(__name__)

# Default cache directory for clean covers (local development)
DEFAULT_CACHE_DIR = Path(
    os.getenv(
        "CLEAN_COVER_CACHE_DIR",
        str(Path(__file__).resolve().parents[2] / "data" / "clean_covers"),
    )
)

# CoverBrowser image base URL
# Note: The CloudFront CDN (d29xot63vimef3.cloudfront.net) requires a Referer
# header, but the origin domain serves images directly without restrictions.
COVERBROWSER_BASE = "https://www.coverbrowser.com/image"
GOCOLLECT_IMAGE_RE = re.compile(r"https://img\.gocollect\.com/[^\"'<>\\\s]+")
GOCOLLECT_USER_AGENT = (
    "comic-grader-clean-reference/0.1 "
    "(+https://github.com/comic-grader; validated same-issue reference fetch)"
)


class CleanCoverDiffService:
    """Stage 3: Clean cover comparison for defect detection.

    Compares user's scan against a clean reference cover to find
    objective pixel-level differences that indicate physical defects.
    """

    def __init__(
        self,
        cache_dir: Optional[Path] = None,
        gcd_service=None,
        s3_client=None,
        s3_bucket: Optional[str] = None,
    ):
        """
        Args:
            cache_dir: Local directory for cached clean covers.
            gcd_service: GCD Postgres service for comic lookup.
            s3_client: boto3 S3 client for production cover cache.
            s3_bucket: S3 bucket name for cover storage.
        """
        self._cache_dir = cache_dir or DEFAULT_CACHE_DIR
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._gcd = gcd_service
        self._s3 = s3_client
        self._s3_bucket = s3_bucket

    @property
    def is_available(self) -> bool:
        """Check if the diff service has minimum requirements to run.

        The service can always run if given a clean cover path directly.
        Auto-lookup requires GCD or a valid series name for URL construction.
        """
        return True  # Core diff always works; cover lookup degrades gracefully

    # ─── Clean Cover Sourcing ────────────────────────────────────────

    async def find_clean_cover(
        self,
        series_name: str,
        issue_number: str,
        publisher: str = "",
        year: int = 0,
        side: str = "front",
    ) -> Optional[str]:
        """Look up a clean cover image for the given comic.

        Sourcing chain:
          1. Local cache (fast)
          2. S3 cache (production)
          3. GCD Postgres metadata confirmation
          4. GoCollect high-resolution front cover
          5. CoverBrowser variants

        Args:
            series_name: Comic series title (e.g., "Action Comics")
            issue_number: Issue number as string (e.g., "232")
            publisher: Publisher name (optional, for disambiguation)
            year: Publication year (optional, for disambiguation)
            side: Reference side. CoverBrowser is used only for front covers.

        Returns:
            Local file path to clean cover image, or None if not found.
        """
        side = (side or "front").lower()
        cache_key = self._make_cache_key(series_name, issue_number, year, side=side)

        # 1. Check local cache
        local_path = self._cache_dir / f"{cache_key}.jpg"
        if local_path.exists():
            logger.debug("Clean cover cache HIT: %s", local_path)
            return str(local_path)

        if side != "front":
            logger.info(
                "No validated %s clean reference for %s #%s; skipping reference comparison",
                side,
                series_name,
                issue_number,
            )
            return None

        legacy_local_path = self._cache_dir / f"{self._make_cache_key(series_name, issue_number, year)}.jpg"
        if legacy_local_path.exists():
            logger.debug("Legacy clean cover cache HIT: %s", legacy_local_path)
            return str(legacy_local_path)

        # 2. Check S3 cache (production)
        if self._s3 and self._s3_bucket:
            s3_path = await self._check_s3_cache(cache_key)
            if s3_path:
                return s3_path

        require_gcd = os.getenv("CLEAN_REFERENCE_REQUIRE_GCD", "true").lower() not in {
            "0",
            "false",
            "no",
        }
        catalog = None
        identity = None
        if self._gcd:
            try:
                from app.services.reference_catalog import ReferenceCatalogService
                catalog = ReferenceCatalogService(gcd_service=self._gcd)
                identity = catalog.confirm_identity(
                    title=series_name,
                    issue_number=issue_number,
                    publisher=publisher,
                    year=year,
                )
            except Exception as exc:
                logger.warning("GCD reference metadata validation failed: %s", exc)

        if require_gcd and (identity is None or not identity.confirmed):
            reason = identity.reason if identity is not None else "gcd unavailable"
            logger.info(
                "Skipping CoverBrowser reference for %s #%s: GCD not confirmed (%s)",
                series_name,
                issue_number,
                reason,
            )
            return None

        # 3. Prefer high-resolution GoCollect references when identity is
        # confirmed. GCD validation happens above so we do not grade against an
        # unverified same-title/wrong-issue image.
        if self._gocollect_enabled():
            gocollect_path = self._cache_dir / f"{cache_key}_gocollect.jpg"
            title_for_ref = (
                getattr(identity, "canonical_title", "")
                if identity is not None
                else series_name
            ) or series_name
            issue_for_ref = (
                getattr(identity, "canonical_issue", "")
                if identity is not None
                else issue_number
            ) or issue_number
            downloaded = gocollect_path.exists() or await self._download_gocollect_cover(
                title_for_ref,
                issue_for_ref,
                gocollect_path,
            )
            if downloaded:
                shutil.copy2(gocollect_path, local_path)
                if self._s3 and self._s3_bucket:
                    await self._upload_to_s3(local_path, cache_key)
                return str(local_path)

        # 4. Try GCD-confirmed CoverBrowser candidates.
        candidates = []
        if catalog is not None and identity is not None:
            candidates = catalog.build_coverbrowser_candidates(identity, side=side)

        if not candidates:
            # Fallback only when policy explicitly allows unconfirmed refs.
            slug = self._series_to_slug(series_name)
            for try_slug in self._generate_slug_variants(slug):
                for variant in range(1, 4):
                    candidates.append(
                        type(
                            "CoverCandidate",
                            (),
                            {
                                "source_url": f"{COVERBROWSER_BASE}/{try_slug}/{issue_number}-{variant}.jpg",
                                "variant": str(variant),
                            },
                        )()
                    )

        for candidate in candidates:
            variant_path = self._cache_dir / f"{cache_key}_coverbrowser_v{candidate.variant}.jpg"
            downloaded = variant_path.exists() or await self._download_cover(
                candidate.source_url,
                variant_path,
            )
            if downloaded:
                shutil.copy2(variant_path, local_path)
                if catalog is not None and hasattr(candidate, "identity"):
                    catalog.upsert_candidate(candidate, local_path=str(local_path))
                if self._s3 and self._s3_bucket:
                    await self._upload_to_s3(local_path, cache_key)
                return str(local_path)
            if catalog is not None and hasattr(candidate, "identity"):
                catalog.upsert_candidate(candidate)

        logger.info(
            "No clean cover found for %s #%s — Stage 3 will be skipped",
            series_name, issue_number,
        )
        return None

    # ─── Diff Pipeline ───────────────────────────────────────────────

    async def run_diff(
        self,
        scan_path: str,
        clean_path: str,
        target_width: int = 0,
    ) -> Dict[str, Any]:
        """Run the clean cover diff pipeline on a scan + clean cover pair.

        This is an async wrapper around the core diff logic from
        scripts/clean_cover_diff.py. Modern callers should consume
        defects_scan, whose bboxes are mapped into the active detector image
        coordinate space. defects_v3 is retained only for CLI/back-compat.

        Args:
            scan_path: Path to the user's comic scan.
            clean_path: Path to the clean reference cover.
            target_width: Normalize scan to this width before alignment (0=disable).

        Returns:
            Dict with:
              - defects_scan: list of detector-space defects
              - defects_v3: legacy list of 1200px-width defects
              - global_stats: mean Delta E, toning removed, SSIM diff
              - diff_regions: count of raw regions
        """
        # Import the core diff functions (lazy to avoid import overhead at startup)
        try:
            # Add repo-level scripts dir to path if needed. This service lives
            # under impressable-node/app, while clean_cover_diff.py lives at
            # the repository root under scripts/.
            import sys
            for scripts_dir in reversed(self._clean_cover_diff_module_dirs()):
                scripts_dir_str = str(scripts_dir)
                if scripts_dir_str not in sys.path:
                    sys.path.insert(0, scripts_dir_str)

            from clean_cover_diff import run_diff as _run_diff
        except ImportError as e:
            logger.error("Could not import clean_cover_diff: %s", e)
            return {"defects_v3": [], "error": str(e)}

        # Run the CPU-intensive diff in a thread pool
        result = await asyncio.to_thread(
            _run_diff,
            scan_path,
            clean_path,
            color_threshold=25.0,
            ssim_threshold=0.15,
            min_area=80,
            merge_distance=12,
            target_width=target_width,
            save_images=False,
            output_dir="",
        )

        return result

    async def align_cover(
        self,
        scan_path: str,
        clean_path: str,
    ) -> Dict[str, Any]:
        """Align a validated clean cover and expose its nominal scan footprint.

        This is the lightweight pre-proposal counterpart to ``run_diff``. It
        reuses the exact ORB/homography implementation used by the comparator
        but stops before color/SSIM differencing.
        """

        try:
            import sys

            for scripts_dir in reversed(self._clean_cover_diff_module_dirs()):
                scripts_dir_str = str(scripts_dir)
                if scripts_dir_str not in sys.path:
                    sys.path.insert(0, scripts_dir_str)

            from clean_cover_diff import align_images
        except ImportError as exc:
            logger.error("Could not import clean_cover_diff alignment: %s", exc)
            return {"status": "failed", "error": str(exc)}

        def _align() -> Dict[str, Any]:
            import cv2
            import numpy as np

            scan = cv2.imread(scan_path)
            clean = cv2.imread(clean_path)
            if scan is None:
                raise ValueError(f"Could not load scan: {scan_path}")
            if clean is None:
                raise ValueError(f"Could not load clean reference: {clean_path}")

            scan_height, scan_width = scan.shape[:2]
            clean_height, clean_width = clean.shape[:2]
            _aligned, _clean, homography_scan_to_clean, match_count = align_images(
                scan,
                clean,
            )
            if homography_scan_to_clean is None:
                return {
                    "status": "resized",
                    "scan_size": [scan_width, scan_height],
                    "clean_size": [clean_width, clean_height],
                    "match_count": int(match_count),
                    "homography_scan_to_clean": None,
                    "homography_clean_to_scan": None,
                }

            try:
                homography_clean_to_scan = np.linalg.inv(homography_scan_to_clean)
            except np.linalg.LinAlgError:
                return {
                    "status": "failed",
                    "scan_size": [scan_width, scan_height],
                    "clean_size": [clean_width, clean_height],
                    "match_count": int(match_count),
                    "homography_scan_to_clean": None,
                    "homography_clean_to_scan": None,
                    "error": "homography_not_invertible",
                }

            return {
                "status": "homography",
                "scan_size": [scan_width, scan_height],
                "clean_size": [clean_width, clean_height],
                "match_count": int(match_count),
                "homography_scan_to_clean": [
                    [float(value) for value in row]
                    for row in homography_scan_to_clean.tolist()
                ],
                "homography_clean_to_scan": [
                    [float(value) for value in row]
                    for row in homography_clean_to_scan.tolist()
                ],
            }

        try:
            return await asyncio.to_thread(_align)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Clean-cover alignment prepass failed: %s", exc)
            return {"status": "failed", "error": str(exc)}

    # ─── Internal Helpers ────────────────────────────────────────────

    @staticmethod
    def _clean_cover_diff_module_dirs() -> List[Path]:
        service_path = Path(__file__).resolve()
        candidates = [
            service_path.parents[3] / "scripts",
            service_path.parents[2] / "scripts",
        ]
        return [
            path
            for path in candidates
            if (path / "clean_cover_diff.py").exists()
        ]

    @staticmethod
    def _gocollect_enabled() -> bool:
        # Off unless explicitly enabled: GoCollect's Terms of Use (2025-12-12) forbid automated
        # access and any commercial or non-personal use of site content, and GoCollect declined a
        # partnership. Enable only with written permission from GoCollect.
        return os.getenv("GOCOLLECT_CLEAN_REFERENCE_ENABLED", "false").lower() in {
            "1",
            "true",
            "yes",
        }

    @staticmethod
    def _gocollect_width() -> int:
        try:
            return max(320, int(os.getenv("GOCOLLECT_CLEAN_REFERENCE_WIDTH", "1600")))
        except ValueError:
            return 1600

    @staticmethod
    def _gocollect_min_width() -> int:
        try:
            return max(1, int(os.getenv("GOCOLLECT_CLEAN_REFERENCE_MIN_WIDTH", "800")))
        except ValueError:
            return 800

    @staticmethod
    def _gocollect_slugify_title(title: str) -> str:
        title = re.sub(r"^the\s+", "", title or "", flags=re.IGNORECASE)
        norm = unicodedata.normalize("NFKD", title)
        norm = norm.encode("ascii", "ignore").decode("ascii").lower()
        norm = re.sub(r"[^a-z0-9]+", "-", norm)
        return norm.strip("-")

    @classmethod
    def _gocollect_page_candidates(cls, title: str, issue: str) -> List[str]:
        base = cls._gocollect_slugify_title(title)
        issue_part = re.sub(r"[^0-9a-zA-Z.-]+", "-", issue or "").strip("-").lower()
        if not base or not issue_part:
            return []

        candidates = [f"https://gocollect.com/comic/{base}-{issue_part}"]
        if not (title or "").lower().startswith("the "):
            with_the = cls._gocollect_slugify_title(f"the {title}")
            if with_the and with_the != base:
                candidates.append(f"https://gocollect.com/comic/{with_the}-{issue_part}")
        return candidates

    @staticmethod
    def _gocollect_image_proxy_url_at_width(proxy_url: str, width: int) -> str:
        token = unquote(proxy_url.rsplit("/", 1)[-1])
        token += "=" * (-len(token) % 4)
        payload = json.loads(base64.b64decode(token))
        payload.setdefault("edits", {})["resize"] = {"width": width}
        encoded = base64.b64encode(
            json.dumps(payload, separators=(",", ":")).encode()
        ).decode()
        return "https://img.gocollect.com/" + encoded

    @staticmethod
    def _measure_image(content: bytes) -> Tuple[int, int, str]:
        image = Image.open(io.BytesIO(content))
        image.load()
        return image.size[0], image.size[1], image.format or ""

    async def _download_gocollect_cover(
        self,
        title: str,
        issue: str,
        local_path: Path,
    ) -> bool:
        """Fetch a high-resolution GoCollect clean-reference cover."""
        if not external_reference_fetch_enabled() or not self._gocollect_enabled():
            return False
        width = self._gocollect_width()
        min_width = self._gocollect_min_width()
        headers = {"User-Agent": GOCOLLECT_USER_AGENT}
        try:
            async with httpx.AsyncClient(
                follow_redirects=True,
                timeout=30.0,
                headers=headers,
            ) as client:
                for page_url in self._gocollect_page_candidates(title, issue):
                    page = await client.get(page_url)
                    if page.status_code != 200:
                        logger.debug(
                            "GoCollect reference page miss: %s -> %d",
                            page_url,
                            page.status_code,
                        )
                        continue
                    matches = GOCOLLECT_IMAGE_RE.findall(page.text)
                    if not matches:
                        logger.debug("GoCollect reference page had no image proxy: %s", page_url)
                        continue
                    try:
                        image_url = self._gocollect_image_proxy_url_at_width(
                            matches[0],
                            width,
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("GoCollect image proxy decode failed: %s", exc)
                        continue

                    image = await client.get(image_url)
                    content_type = image.headers.get("content-type", "")
                    if image.status_code != 200 or not content_type.startswith("image/"):
                        logger.debug(
                            "GoCollect image miss: %s -> %d %s",
                            image_url,
                            image.status_code,
                            content_type,
                        )
                        continue
                    try:
                        image_w, image_h, image_format = self._measure_image(image.content)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("GoCollect image validation failed: %s", exc)
                        continue
                    if image_w < min_width:
                        logger.debug(
                            "GoCollect image too small for %s #%s: %dx%d",
                            title,
                            issue,
                            image_w,
                            image_h,
                        )
                        continue

                    local_path.parent.mkdir(parents=True, exist_ok=True)
                    local_path.write_bytes(image.content)
                    logger.info(
                        "Downloaded GoCollect clean cover: %s #%s (%dx%d %s)",
                        title,
                        issue,
                        image_w,
                        image_h,
                        image_format,
                    )
                    return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("GoCollect clean cover lookup failed for %s #%s: %s", title, issue, exc)
        return False

    def _make_cache_key(
        self,
        series_name: str,
        issue_number: str,
        year: int = 0,
        side: str = "",
    ) -> str:
        """Generate a deterministic cache key for a cover image.

        Format: {slug}_{issue}[_{year}][_side]
        """
        slug = self._series_to_slug(series_name)
        key = f"{slug}_{issue_number}"
        if year:
            key += f"_{year}"
        if side:
            key += f"_{side}"
        return key

    @staticmethod
    def _series_to_slug(series_name: str) -> str:
        """Convert series name to CoverBrowser URL slug.

        Examples:
            'Action Comics' -> 'action-comics'
            'Amazing Spider-Man' -> 'amazing-spider-man'
            'Batman (1940)' -> 'batman'
            "Thor (1962 Marvel 1st Series)" -> 'thor'
        """
        # Remove parenthetical suffixes like "(1940)" or "(1st Series)"
        name = re.sub(r'\s*\(.*?\)\s*', ' ', series_name)
        # Lowercase and clean
        slug = name.lower().strip()
        slug = re.sub(r'[^a-z0-9\s-]', '', slug)
        slug = re.sub(r'\s+', '-', slug)
        slug = slug.strip('-')
        return slug

    @staticmethod
    def _generate_slug_variants(base_slug: str) -> List[str]:
        """Generate slug variants to try for CoverBrowser lookup.

        CoverBrowser uses different slug conventions for some series:
          - "avengers" vs "the-avengers"
          - "incredible-hulk" vs "hulk"
          - "uncanny-x-men" vs "x-men"

        Returns a list of slugs to try, primary first.
        """
        variants = [base_slug]

        # Try with/without "the-" prefix
        if base_slug.startswith("the-"):
            variants.append(base_slug[4:])
        else:
            variants.append(f"the-{base_slug}")

        # Common series abbreviation mappings
        SERIES_ALIASES = {
            "amazing-spider-man": ["amazing-spiderman"],
            "amazing-spiderman": ["amazing-spider-man"],
            "incredible-hulk": ["hulk"],
            "hulk": ["incredible-hulk"],
            "uncanny-x-men": ["x-men"],
            "captain-america": ["tales-of-suspense"],
            "iron-man": ["tales-of-suspense"],
            "thor": ["journey-into-mystery"],
        }
        if base_slug in SERIES_ALIASES:
            variants.extend(SERIES_ALIASES[base_slug])

        return variants

    async def _download_cover(self, url: str, local_path: Path) -> bool:
        """Download a cover image from URL to local path.

        Returns True if successful, False otherwise.
        """
        if not external_reference_fetch_enabled():
            return False
        headers = {
            "User-Agent": "Mozilla/5.0 (compatible; GradeCast/1.0)",
            "Referer": "https://www.coverbrowser.com/",
        }
        try:
            async with httpx.AsyncClient(
                timeout=15.0, headers=headers
            ) as client:
                resp = await client.get(url, follow_redirects=True)
                if resp.status_code == 200:
                    content_type = resp.headers.get("content-type", "")
                    if "image" in content_type or len(resp.content) > 1000:
                        local_path.parent.mkdir(parents=True, exist_ok=True)
                        local_path.write_bytes(resp.content)
                        logger.info(
                            "Downloaded clean cover: %s (%d bytes)",
                            url, len(resp.content),
                        )
                        return True
                    else:
                        logger.debug("Not an image: %s (%s)", url, content_type)
                else:
                    logger.debug(
                        "Cover download failed: %s -> %d",
                        url, resp.status_code,
                    )
        except Exception as e:
            logger.warning("Cover download error: %s -> %s", url, e)
        return False

    async def _check_s3_cache(self, cache_key: str) -> Optional[str]:
        """Check S3 for a cached clean cover.

        Returns local file path if found and downloaded, else None.
        """
        if not self._s3 or not self._s3_bucket:
            return None

        s3_key = f"clean_covers/{cache_key}.jpg"
        local_path = self._cache_dir / f"{cache_key}.jpg"

        try:
            await asyncio.to_thread(
                self._s3.download_file,
                self._s3_bucket,
                s3_key,
                str(local_path),
            )
            logger.debug("S3 cache HIT: %s", s3_key)
            return str(local_path)
        except Exception:
            return None

    async def _upload_to_s3(self, local_path: Path, cache_key: str) -> None:
        """Upload a clean cover to S3 for future use."""
        if not self._s3 or not self._s3_bucket:
            return

        s3_key = f"clean_covers/{cache_key}.jpg"
        try:
            await asyncio.to_thread(
                self._s3.upload_file,
                str(local_path),
                self._s3_bucket,
                s3_key,
            )
            logger.debug("Uploaded to S3: %s", s3_key)
        except Exception as e:
            logger.warning("S3 upload failed: %s", e)

    async def _gcd_lookup_slug(
        self,
        series_name: str,
        issue_number: str,
        publisher: str = "",
        year: int = 0,
    ) -> Optional[str]:
        """Look up the series in GCD and return the CoverBrowser slug.

        GCD provides authoritative series names which may differ from
        user input or YOLO-extracted names.
        """
        try:
            results = await asyncio.to_thread(
                self._gcd.search_series,
                series_name,
                publisher=publisher or None,
                year=year or None,
                limit=3,
            )

            if results:
                # Use the best match series name for slug construction
                best = results[0]
                gcd_name = best.get("series_name", series_name)
                slug = self._series_to_slug(gcd_name)
                logger.debug(
                    "GCD lookup: '%s' -> '%s' -> slug '%s'",
                    series_name, gcd_name, slug,
                )
                return slug
        except Exception as e:
            logger.warning("GCD lookup failed: %s", e)

        return None
