"""Policy switch for downloading clean-reference cover images from outside sites.

Robert, 2026-10-02: clean-reference images from outside sources stay off for now. GoCollect's
Terms of Use forbid scraping and commercial use, GCD's cover images sit behind a bot challenge
and are not licensed for this use, and Metron and Ximilar provide no images. Every external cover
download (CoverBrowser, GoCollect) checks this switch first, so with it off the reference stages
only use covers already on disk, in S3, or supplied with the session.

Set CLEAN_REFERENCE_FETCH_ENABLED=true only once a source has granted permission.
"""
import logging
import os

logger = logging.getLogger(__name__)
_logged_refusal = False


def external_reference_fetch_enabled() -> bool:
    global _logged_refusal
    enabled = os.getenv("CLEAN_REFERENCE_FETCH_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
    if not enabled and not _logged_refusal:
        logger.info("External clean-reference downloads are off (CLEAN_REFERENCE_FETCH_ENABLED is not set)")
        _logged_refusal = True
    return enabled
