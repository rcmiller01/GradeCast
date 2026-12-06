"""
Evidence packet dumper — debugging time machine and dataset builder.

Dumps the full pipeline evidence for a single image to disk:
  - crop / overlay / tight masked crop (JPEG)
  - evidence JSON (all metrics + proximity zones)
  - VLM response + final decision (when available)
  - funnel summary (counts at each stage)

Usage:
    from app.services.evidence_dumper import EvidenceDumper

    dumper = EvidenceDumper(output_dir="output/evidence_dump")
    dumper.dump_detection(image_id, det_index, detection_dict, crop_image)
    dumper.dump_funnel(image_id, funnel_dict)
    dumper.dump_vlm_response(image_id, det_index, prompt, response)
"""

import base64
import io
import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from PIL import Image

logger = logging.getLogger(__name__)


class EvidenceDumper:
    """Dump pipeline evidence artifacts to disk for debugging and review."""

    def __init__(self, output_dir: str = "output/evidence_dump", enabled: bool = True):
        self.output_dir = Path(output_dir)
        self.enabled = enabled
        if enabled:
            self.output_dir.mkdir(parents=True, exist_ok=True)

    def _img_dir(self, image_id: Any) -> Path:
        d = self.output_dir / f"img_{image_id}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _det_dir(self, image_id: Any, det_index: int, class_name: str = "unk") -> Path:
        d = self._img_dir(image_id) / f"det_{det_index:03d}_{class_name}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def dump_detection(
        self,
        image_id: Any,
        det_index: int,
        detection: Dict[str, Any],
        crop: Optional[Image.Image] = None,
    ):
        """Dump a single detection with all evidence."""
        if not self.enabled:
            return

        class_name = detection.get("class_name", "unk")
        det_dir = self._det_dir(image_id, det_index, class_name)

        # Save raw crop
        if crop is not None:
            crop.save(det_dir / "crop.jpg", quality=90)

        # Save evidence images (overlay + masked crop)
        ev_images = detection.get("evidence_images", {})
        for key, b64_data in ev_images.items():
            try:
                img_bytes = base64.b64decode(b64_data)
                with open(det_dir / f"{key}.jpg", "wb") as f:
                    f.write(img_bytes)
            except Exception as e:
                logger.warning("Failed to decode evidence image %s: %s", key, e)

        # Save evidence packet numeric features
        packet = detection.get("_evidence_packet")
        if packet and hasattr(packet, "numeric_features"):
            with open(det_dir / "evidence_features.json", "w") as f:
                json.dump(packet.numeric_features, f, indent=2)

        # Save detection metadata (excluding large binary fields)
        meta = {}
        for k, v in detection.items():
            if k in ("_evidence_packet", "evidence_images"):
                continue
            if k == "mask_rle" and v:
                # Save mask RLE separately for space, just note its presence
                meta["has_mask_rle"] = True
                meta["mask_rle_counts_len"] = len(v.get("counts", []))
            else:
                meta[k] = v
        with open(det_dir / "detection.json", "w") as f:
            json.dump(meta, f, indent=2, default=str)

        # Save full mask RLE if present
        mask_rle = detection.get("mask_rle")
        if mask_rle:
            with open(det_dir / "mask_rle.json", "w") as f:
                json.dump(mask_rle, f)

    def dump_vlm_response(
        self,
        image_id: Any,
        det_index: int,
        class_name: str,
        prompt: str,
        response: Optional[Dict[str, Any]],
        latency_ms: float = 0.0,
    ):
        """Dump VLM prompt/response pair for a detection."""
        if not self.enabled:
            return

        det_dir = self._det_dir(image_id, det_index, class_name)
        vlm_data = {
            "prompt": prompt,
            "response": response,
            "latency_ms": latency_ms,
            "timestamp": time.time(),
        }
        with open(det_dir / "vlm_exchange.json", "w") as f:
            json.dump(vlm_data, f, indent=2)

    def dump_funnel(
        self,
        image_id: Any,
        funnel: Dict[str, Any],
    ):
        """Dump funnel metrics for an image."""
        if not self.enabled:
            return

        img_dir = self._img_dir(image_id)
        with open(img_dir / "funnel.json", "w") as f:
            json.dump(funnel, f, indent=2, default=str)

    def dump_final_decision(
        self,
        image_id: Any,
        grade_result: Dict[str, Any],
    ):
        """Dump final grading decision for an image."""
        if not self.enabled:
            return

        img_dir = self._img_dir(image_id)
        with open(img_dir / "grade_result.json", "w") as f:
            json.dump(grade_result, f, indent=2, default=str)

    def dump_batch_summary(
        self,
        summary: Dict[str, Any],
    ):
        """Dump batch-level summary."""
        if not self.enabled:
            return

        with open(self.output_dir / "batch_summary.json", "w") as f:
            json.dump(summary, f, indent=2)
        logger.info("Batch summary dumped to %s", self.output_dir / "batch_summary.json")
