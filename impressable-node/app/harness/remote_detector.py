"""Proposals from a detection service instead of local models (alpha plan M3, item 3.4; decision D7).

A self-hosted copy without the trained models can send each photo to a detection service, such as the
hosted GradeCast one, with its subscription key. The service answers with the raw predictions its RF-DETR
models make, already held to its own floors (app/services/detector_service.py). This agent stands in the
worker's list of RF-DETR detectors and gives back those rows from `detect_raw`, so the staged-triage path
that follows is the same code as with local models.

Settings: PREMIUM_PROPOSAL_DETECTORS=remote, PREMIUM_REMOTE_DETECTOR_URL, PREMIUM_REMOTE_DETECTOR_KEY.
A refused or failed call gives no rows and a failed health record, so a view with no working source fails
the job loudly instead of grading a cover with no proposals. The key is never logged or shown.
"""
from __future__ import annotations

import io
import logging
import os
from typing import Any, Dict, List, Optional

import httpx
from PIL import Image

from app.harness.agents import _record_detection_health

logger = logging.getLogger(__name__)

SCHEMA = "gradecast_detect_v1"
DEFAULT_TIMEOUT_SECONDS = 120.0


class RemoteDetectorAgent:
    """One detector in the worker's list, backed by a detection service."""

    def __init__(self, url: str, key: str, *, timeout: Optional[float] = None,
                 transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self.url = url.rstrip("/")
        self.__key = key
        self._model_id = "remote"
        self._target_class_name = ""
        self._confidence_threshold = 0.0
        self._timeout = timeout or float(os.getenv("PREMIUM_REMOTE_DETECTOR_TIMEOUT_SEC", DEFAULT_TIMEOUT_SECONDS))
        self._transport = transport
        self.last_detection_health: Dict[str, Any] = {}
        # The models and floor set behind the last answer: they name the staged-triage receipt.
        self.last_models: List[Dict[str, Any]] = []
        self.last_floor_set: Optional[str] = None

    def __repr__(self) -> str:                      # never the key
        return f"RemoteDetectorAgent(url={self.url!r})"

    async def detect_raw(self, image: Image.Image, view: Any) -> List[Dict[str, Any]]:
        view_name = getattr(view, "value", str(view))
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, format="JPEG", quality=95)
        try:
            async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
                answer = await client.post(
                    f"{self.url}/v1/detect",
                    headers={"Authorization": f"Bearer {self.__key}"},
                    files={"image": (f"{view_name}.jpg", buffer.getvalue(), "image/jpeg")},
                    data={"view": view_name},
                )
        except httpx.HTTPError as exc:
            logger.warning("Remote detection for %s did not answer: %s", view_name, type(exc).__name__)
            _record_detection_health(self, {"outcome": "failed", "error": f"unreachable:{type(exc).__name__}"})
            return []
        if answer.status_code != 200:
            logger.warning("Remote detection for %s refused: HTTP %s", view_name, answer.status_code)
            _record_detection_health(self, {"outcome": "failed", "error": f"http_{answer.status_code}"})
            return []
        try:
            body = answer.json()
            rows = [dict(row) for row in body["predictions"]]
            if body.get("schema") != SCHEMA:
                raise ValueError(f"schema {body.get('schema')!r}")
        except Exception as exc:
            logger.warning("Remote detection for %s gave an answer that could not be read: %s", view_name, exc)
            _record_detection_health(self, {"outcome": "failed", "error": "unreadable_answer"})
            return []
        self.last_models = [dict(model) for model in body.get("models") or []]
        self.last_floor_set = body.get("floor_set")
        _record_detection_health(self, {
            "outcome": "succeeded" if rows else "empty", "proposal_count": len(rows),
            "raw_predict_count": len(rows), "floor_set": body.get("floor_set"),
        })
        return rows

    async def detect(self, image: Image.Image, view: Any) -> List[Dict[str, Any]]:
        raise RuntimeError("remote detection gives raw predictions only: it needs PREMIUM_STAGED_TRIAGE_MODE=active")
