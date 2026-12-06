"""Jev (TypeSafe System One) reads over describer and judge text.

Jev is text-only, so it never supplies visual facts. It answers narrow Nouls
(framed so "yes" means a problem) over the describer's features and, after the
judge, over both models' notes; code combines the answers.

- Router (after the describer): when every describer feature says no damage,
  Jev checks the "no" is clean. A clean "no" settles the region as rejected
  without a judge call; any risk sends it to the judge.
- Read (after the judge): for regions going to human review, Jev reads the
  describer and judge notes side by side. Its read is attached as text and
  scores only; it never changes a verdict or removes a box.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict, List, Mapping, Optional, Sequence

import httpx

from app.core.type_guards import is_strict_number

logger = logging.getLogger(__name__)

JEV_API_URL = "https://api.typesafe.ai/v1/systemone"
# Pinned: "jev-latest" is an alias TypeSafe moves on release, which would change
# calibrated router/read behaviour with no code change. PREMIUM_JEV_MODEL lets a
# replay target another version (e.g. jev-1.14.0) without editing code.
JEV_MODEL = os.environ.get("PREMIUM_JEV_MODEL", "").strip() or "jev-1.13.0"
ROUTER_VERSION = "jev_describer_router.v1"
READ_VERSION = "jev_review_read.v1"

ROUTER_QUESTIONS: Dict[str, Dict[str, str]] = {
    "physical_irregularity": {
        "type": "noul",
        "instructions": (
            "Each finding was labelled as not damage. Does any finding nevertheless "
            "describe a physical irregularity of the paper itself: something "
            "protruding, missing, lifted, bent, folded, creased, dented, torn, split, "
            "chipped, worn, rubbed, stained, or discoloured? A normal straight cut "
            "edge, printed artwork, the background or table, and lighting are not "
            "irregularities of the paper."
        ),
    },
    "hedged": {
        "type": "noul",
        "instructions": (
            "Does any finding leave open that damage might be present, for example "
            "by saying it is possible, may be, appears to be, or could be damage, or "
            "that the area is unclear or hard to see?"
        ),
    },
    "unexplained": {
        "type": "noul",
        "instructions": (
            "Is any finding missing a specific harmless explanation of what is "
            "visible? Specific harmless explanations are: printed artwork or text, "
            "the background or table surface, glare or lighting, or the normal cut "
            "edge or construction of the comic."
        ),
    },
}

READ_QUESTIONS: Dict[str, Dict[str, Any]] = {
    "same_feature": {
        "type": "noul",
        "instructions": (
            "Do the describer and the judge describe the same physical feature in "
            "the same place (even if they disagree about whether it is damage)?"
        ),
    },
    "family_only_dispute": {
        "type": "noul",
        "instructions": (
            "Do the describer and the judge both say physical damage is present, "
            "and differ only about which type of defect it is or where its box "
            "should be?"
        ),
    },
    "judge_attributes_to_artifact": {
        "type": "noul",
        "instructions": (
            "Does the judge attribute the proposed mark to printed artwork, the "
            "background or table, glare or lighting, or the normal cut edge rather "
            "than to damage of the paper?"
        ),
    },
    "describer_claim_specific": {
        "type": "noul",
        "instructions": (
            "Does the describer make a specific physical damage claim, naming a "
            "concrete tear, chip, crease, fold, wear, stain, or missing paper and "
            "where it is?"
        ),
    },
    "read": {
        "type": "choice",
        "instructions": (
            "Reading only these two notes, which outcome do they best support for "
            "this region? Choose needs_human when the notes conflict on whether "
            "damage exists, or when neither is specific."
        ),
        "criteria": {
            "damage_present": (
                "Both notes support real physical damage at this region; any "
                "disagreement is only about the defect type or the box."
            ),
            "not_damage": (
                "The notes support that the region is printed art, background, "
                "glare, or the normal cut edge, not damage."
            ),
            "needs_human": (
                "The notes conflict on whether damage exists, or neither gives "
                "enough specific evidence to decide."
            ),
        },
    },
}


def _api_key() -> str:
    return os.environ.get("TYPESAFE_API_KEY", "").strip()


def _timeout_sec() -> float:
    try:
        return max(1.0, float(os.environ.get("PREMIUM_JEV_TIMEOUT_SEC", "20")))
    except ValueError:
        return 20.0


async def jev_call(
    state: Mapping[str, Any],
    questions: Mapping[str, Any],
    *,
    api_key: Optional[str] = None,
    max_attempts: int = 3,
) -> Optional[Dict[str, Any]]:
    """One System One call. Returns the response body, or None on failure."""
    key = api_key or _api_key()
    if not key:
        return None
    payload = {"model": JEV_MODEL, "state": dict(state), "questions": dict(questions)}
    delay = 1.0
    for attempt in range(1, max_attempts + 1):
        try:
            async with httpx.AsyncClient(timeout=_timeout_sec()) as client:
                resp = await client.post(
                    JEV_API_URL,
                    json=payload,
                    headers={"Authorization": f"Bearer {key}"},
                )
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_attempts:
                await asyncio.sleep(delay)
                delay *= 2
                continue
            resp.raise_for_status()
            return resp.json()
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
            if attempt < max_attempts:
                await asyncio.sleep(delay)
                delay *= 2
                continue
            logger.warning("Jev call failed: %s", exc)
            return None
        except (httpx.HTTPStatusError, ValueError) as exc:
            logger.warning("Jev call failed: %s", exc)
            return None
    return None


def _findings(features: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "what_is_visible": str(f.get("what_is_visible") or ""),
            "where": str(f.get("location_in_crop") or ""),
            "labelled_damage": str(f.get("physical_damage") or ""),
            "labelled_family": str(f.get("family") or ""),
            "not_damage_kind": str(f.get("not_damage_kind") or ""),
        }
        for f in features
    ]


def describer_all_no(features: Sequence[Mapping[str, Any]]) -> bool:
    values = [str(f.get("physical_damage") or "") for f in features]
    return bool(values) and all(value == "no" for value in values)


def _noul(answers: Mapping[str, Any], name: str) -> Optional[float]:
    try:
        return float((answers.get(name) or {}).get("noul"))
    except (TypeError, ValueError):
        return None


async def route_describer_no(
    *,
    features: Sequence[Mapping[str, Any]],
    proposed_class: str,
    view: str,
    max_risk: float,
) -> Dict[str, Any]:
    """Check an all-"no" describer reply. settle=True means skip the judge."""
    body = await jev_call(
        {
            "proposed_defect": proposed_class,
            "view": view,
            "describer_findings": _findings(features),
        },
        ROUTER_QUESTIONS,
    )
    if body is None:
        return {"version": ROUTER_VERSION, "settle": False, "error": "jev_unavailable"}
    answers = body.get("answers") or {}
    scores = {name: _noul(answers, name) for name in ROUTER_QUESTIONS}
    known = [value for value in scores.values() if value is not None]
    risk = max(known) if len(known) == len(scores) else None
    return {
        "version": ROUTER_VERSION,
        "settle": risk is not None and risk < max_risk,
        "risk": risk,
        "max_risk": max_risk,
        "scores": scores,
    }


async def read_review_case(
    *,
    features: Sequence[Mapping[str, Any]],
    proposed_class: str,
    view: str,
    judge_verdict: str,
    judge_class: str,
    judge_evidence: str,
    review_reasons: Sequence[str],
) -> Dict[str, Any]:
    """Jev's read of a review case. Advisory text and scores only."""
    body = await jev_call(
        {
            "proposed_defect": proposed_class,
            "view": view,
            "describer_findings": _findings(features),
            "judge": {
                "verdict": judge_verdict,
                "defect_type": judge_class,
                "evidence": judge_evidence,
            },
            "why_flagged_for_review": list(review_reasons),
        },
        READ_QUESTIONS,
    )
    if body is None:
        return {"version": READ_VERSION, "error": "jev_unavailable"}
    answers = body.get("answers") or {}
    read = answers.get("read") or {}
    out = {
        "version": READ_VERSION,
        "read": read.get("choice"),
        "confidence": read.get("confidence"),
        "probabilities": read.get("probabilities"),
        "scores": {name: _noul(answers, name) for name in READ_QUESTIONS if name != "read"},
    }
    out["text"] = read_text(out)
    return out


def read_text(read: Mapping[str, Any]) -> str:
    """One line for the audit notes, e.g. 'Jev read: damage_present (0.82); ...'."""
    if read.get("error"):
        return f"Jev read unavailable ({read['error']})"
    scores = read.get("scores") or {}
    cues = ", ".join(
        f"{name}={value:.2f}" for name, value in scores.items() if isinstance(value, float)
    )
    confidence = read.get("confidence")
    conf = f"{confidence:.2f}" if is_strict_number(confidence) else "n/a"
    return f"Jev read: {read.get('read')} ({conf}); {cues}"
