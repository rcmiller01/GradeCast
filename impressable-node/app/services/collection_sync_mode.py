"""Which phones may sync the collection (docs/PLAN_20261009_one_collection_android_sync.md, section 6b).

The node decides; the phone only asks. The mode for an account, strongest first:
``COLLECTION_SYNC_OFF_USER_IDS`` (a per-account kill switch), ``COLLECTION_SYNC_FULL_USER_IDS``,
``COLLECTION_SYNC_READONLY_USER_IDS``, then ``COLLECTION_SYNC_DEFAULT`` (``off`` when unset or unreadable).
The environment is read on every call, so a change needs no restart.

``off``: neither the change feed nor write ops answer. ``read_only``: the feed answers, ops do not. ``full``: both.
Only the phone's two routes are gated; the older collection routes the web app uses are not.
"""

from __future__ import annotations

import os
from typing import Dict, Set

from fastapi import HTTPException

OFF, READ_ONLY, FULL = "off", "read_only", "full"
MODES = (OFF, READ_ONLY, FULL)


def _ids(name: str) -> Set[str]:
    return {part.strip() for part in os.getenv(name, "").split(",") if part.strip()}


def mode_for(user_id: str) -> str:
    if user_id in _ids("COLLECTION_SYNC_OFF_USER_IDS"):
        return OFF
    if user_id in _ids("COLLECTION_SYNC_FULL_USER_IDS"):
        return FULL
    if user_id in _ids("COLLECTION_SYNC_READONLY_USER_IDS"):
        return READ_ONLY
    default = os.getenv("COLLECTION_SYNC_DEFAULT", OFF).strip().lower()
    return default if default in MODES else OFF


def describe(user_id: str) -> Dict[str, object]:
    mode = mode_for(user_id)
    return {"mode": mode, "reads": mode in (READ_ONLY, FULL), "writes": mode == FULL}


def require_reads(user_id: str) -> None:
    _require(user_id, writes=False)


def require_writes(user_id: str) -> None:
    _require(user_id, writes=True)


def _require(user_id: str, *, writes: bool) -> None:
    state = describe(user_id)
    if not (state["writes"] if writes else state["reads"]):
        raise HTTPException(
            status_code=403,
            detail={"code": "collection_sync_disabled", "mode": state["mode"]},
        )
