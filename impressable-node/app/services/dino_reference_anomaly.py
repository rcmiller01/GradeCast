"""DINO clean-reference anomaly proposal scaffold.

DINO is used as a frozen reference-delta scout: it compares a submitted scan
against a validated clean same-issue reference and emits class-agnostic proposal
regions. Those proposals are advisory until downstream detectors/VLMs turn them
into verified DefectEvidence.

This D2 scaffold intentionally keeps model loading lazy and disabled by default.
It provides the runtime contract, config surface, cache keying, and the component
proposal selection logic proven in the D1 benchmark.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.core.type_guards import is_strict_number


DINO_REFERENCE_PROPOSAL_SOURCE = "dino_reference_delta"
DINO_REFERENCE_CLASS_ID = -1
DINO_REFERENCE_CLASS_NAME = "dino_reference_anomaly"
DEFAULT_DINO_REFERENCE_MODEL_ID = "facebook/dinov3-vits16-pretrain-lvd1689m"
DINO_REFERENCE_CACHE_SCHEMA = "dino_reference_embedding_cache.v2"
IMAGE_MEAN = (0.485, 0.456, 0.406)
IMAGE_STD = (0.229, 0.224, 0.225)

NormalizedBox = tuple[float, float, float, float]


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _boolish(value: Any, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if is_strict_number(value):
        return bool(value)
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "t", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "f", "no", "n", "off"}:
        return False
    return default


def _normalize_box(box: Sequence[float]) -> NormalizedBox:
    if len(box) != 4:
        raise ValueError(f"expected four box coordinates, got {box!r}")
    x0, y0, x1, y1 = (_clamp01(float(value)) for value in box)
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    return (x0, y0, x1, y1)


def box_area(box: NormalizedBox) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def intersection_area(a: NormalizedBox, b: NormalizedBox) -> float:
    return box_area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def overlap_over_min_area(a: NormalizedBox, b: NormalizedBox) -> float:
    smallest = min(box_area(a), box_area(b))
    return intersection_area(a, b) / smallest if smallest > 0 else 0.0


def boxes_touch_or_overlap(a: NormalizedBox, b: NormalizedBox, *, gap: float = 0.0) -> bool:
    return (
        a[0] <= b[2] + gap
        and b[0] <= a[2] + gap
        and a[1] <= b[3] + gap
        and b[1] <= a[3] + gap
    )


def union_box(boxes: Sequence[NormalizedBox], *, pad: float = 0.0) -> NormalizedBox:
    if not boxes:
        return (0.0, 0.0, 0.0, 0.0)
    return (
        _clamp01(min(box[0] for box in boxes) - pad),
        _clamp01(min(box[1] for box in boxes) - pad),
        _clamp01(max(box[2] for box in boxes) + pad),
        _clamp01(max(box[3] for box in boxes) + pad),
    )


def _effective_component_max_area(
    tiles: Sequence["DINOReferenceTile"],
    configured_max_area: float,
    *,
    component_pad: float,
) -> float:
    single_tile_area = max(
        (box_area(union_box([tile.box], pad=component_pad)) for tile in tiles),
        default=0.0,
    )
    return max(float(configured_max_area), single_tile_area)


def normalized_xyxy_to_pixel_xywh(
    box: NormalizedBox,
    image_width: int,
    image_height: int,
) -> list[float]:
    x0, y0, x1, y1 = box
    return [
        round(x0 * image_width, 3),
        round(y0 * image_height, 3),
        round(max(0.0, x1 - x0) * image_width, 3),
        round(max(0.0, y1 - y0) * image_height, 3),
    ]


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _round_to_multiple(value: float, multiple: int) -> int:
    return max(multiple, int(round(value / multiple)) * multiple)


def _tile_positions(length: int, tile_size: int, overlap: float) -> list[int]:
    if length <= tile_size:
        return [0]
    step = max(1, int(round(tile_size * (1.0 - overlap))))
    positions = list(range(0, max(1, length - tile_size + 1), step))
    last = length - tile_size
    if positions[-1] != last:
        positions.append(last)
    return positions


def _iter_tile_boxes(width: int, height: int, tile_size: int, overlap: float) -> list[tuple[int, int, int, int]]:
    tile_w = min(tile_size, width)
    tile_h = min(tile_size, height)
    boxes: list[tuple[int, int, int, int]] = []
    for y in _tile_positions(height, tile_h, overlap):
        for x in _tile_positions(width, tile_w, overlap):
            boxes.append((x, y, x + tile_w, y + tile_h))
    return boxes


def _percentile_for_score(score: float, sorted_scores: Sequence[float]) -> float:
    if not sorted_scores:
        return 0.0
    count = sum(1 for value in sorted_scores if value <= score)
    return 100.0 * count / len(sorted_scores)


def _cosine_distance(a: Any, b: Any) -> float:
    import numpy as np

    denom = (np.linalg.norm(a) * np.linalg.norm(b)) + 1e-8
    return float(1.0 - (np.dot(a, b) / denom))


def _patch_distances(a: Any, b: Any) -> Any:
    import numpy as np

    a_norm = a / (np.linalg.norm(a, axis=1, keepdims=True) + 1e-8)
    b_norm = b / (np.linalg.norm(b, axis=1, keepdims=True) + 1e-8)
    return 1.0 - np.sum(a_norm * b_norm, axis=1)


def _patch_p95(a: Any, b: Any) -> float:
    import numpy as np

    return float(np.percentile(_patch_distances(a, b), 95))


def _open_rgb(path: Path) -> Any:
    from PIL import Image

    return Image.open(path).convert("RGB")


@dataclass(frozen=True)
class DINOReferenceAnomalyConfig:
    enabled: bool = False
    model_id: str = DEFAULT_DINO_REFERENCE_MODEL_ID
    proposal_source: str = DINO_REFERENCE_PROPOSAL_SOURCE
    proposal_mode: str = "component"
    min_percentile: float = 75.0
    min_score: float = 0.02
    proposal_confidence: float = 0.35
    max_proposals_per_view: int = 10
    component_min_overlap: float = 0.45
    component_pad: float = 0.0
    component_max_area: float = 0.15
    stitched_seed_score: float = 0.08
    stitched_grow_score: float = 0.02
    stitched_min_patches: int = 2
    image_size: int = 448
    tile_size: int = 336
    tile_overlap: float = 0.5
    align: bool = True
    require_alignment: bool = True
    min_inlier_ratio: float = 0.20
    max_reprojection_error: float = 5.0
    min_match_coverage: float = 0.50
    allow_upscale: bool = True
    cache_dir: Path | None = None
    max_memory_cache_entries: int = 128
    max_disk_cache_mb: float = 2048.0
    heatmap_dir: Path | None = None
    persist_heatmaps: bool = False
    device: str = "auto"

    @classmethod
    def from_settings(cls, settings_obj: Any | None = None) -> "DINOReferenceAnomalyConfig":
        if settings_obj is None:
            from app.core.config import settings as settings_obj

        cache_dir = getattr(settings_obj, "DINO_REFERENCE_CACHE_DIR", None)
        return cls(
            enabled=_boolish(getattr(settings_obj, "DINO_REFERENCE_ANOMALY_ENABLED", False)),
            model_id=str(getattr(settings_obj, "DINO_REFERENCE_MODEL_ID", DEFAULT_DINO_REFERENCE_MODEL_ID)),
            proposal_source=str(
                getattr(settings_obj, "DINO_REFERENCE_PROPOSAL_SOURCE", DINO_REFERENCE_PROPOSAL_SOURCE)
            ),
            proposal_mode=str(getattr(settings_obj, "DINO_REFERENCE_PROPOSAL_MODE", "component")),
            min_percentile=float(getattr(settings_obj, "DINO_REFERENCE_MIN_PERCENTILE", 75.0)),
            min_score=float(getattr(settings_obj, "DINO_REFERENCE_MIN_SCORE", 0.02)),
            proposal_confidence=float(
                getattr(settings_obj, "DINO_REFERENCE_PROPOSAL_CONFIDENCE", 0.35)
            ),
            max_proposals_per_view=int(getattr(settings_obj, "DINO_REFERENCE_MAX_PROPOSALS_PER_VIEW", 10)),
            component_min_overlap=float(getattr(settings_obj, "DINO_REFERENCE_COMPONENT_MIN_OVERLAP", 0.45)),
            component_pad=float(getattr(settings_obj, "DINO_REFERENCE_COMPONENT_PAD", 0.0)),
            component_max_area=float(getattr(settings_obj, "DINO_REFERENCE_COMPONENT_MAX_AREA", 0.15)),
            stitched_seed_score=float(getattr(settings_obj, "DINO_REFERENCE_STITCHED_SEED_SCORE", 0.08)),
            stitched_grow_score=float(getattr(settings_obj, "DINO_REFERENCE_STITCHED_GROW_SCORE", 0.02)),
            stitched_min_patches=int(getattr(settings_obj, "DINO_REFERENCE_STITCHED_MIN_PATCHES", 2)),
            image_size=int(getattr(settings_obj, "DINO_REFERENCE_IMAGE_SIZE", 448)),
            tile_size=int(getattr(settings_obj, "DINO_REFERENCE_TILE_SIZE", 336)),
            tile_overlap=float(getattr(settings_obj, "DINO_REFERENCE_TILE_OVERLAP", 0.5)),
            align=_boolish(getattr(settings_obj, "DINO_REFERENCE_ALIGN", True), default=True),
            require_alignment=_boolish(
                getattr(settings_obj, "DINO_REFERENCE_REQUIRE_ALIGNMENT", True),
                default=True,
            ),
            min_inlier_ratio=float(getattr(settings_obj, "DINO_REFERENCE_MIN_INLIER_RATIO", 0.20)),
            max_reprojection_error=float(getattr(settings_obj, "DINO_REFERENCE_MAX_REPROJECTION_ERROR", 5.0)),
            min_match_coverage=float(getattr(settings_obj, "DINO_REFERENCE_MIN_MATCH_COVERAGE", 0.50)),
            allow_upscale=_boolish(
                getattr(settings_obj, "DINO_REFERENCE_ALLOW_UPSCALE", True),
                default=True,
            ),
            cache_dir=Path(cache_dir) if cache_dir else None,
            max_memory_cache_entries=int(
                getattr(settings_obj, "DINO_REFERENCE_MAX_MEMORY_CACHE_ENTRIES", 128)
            ),
            max_disk_cache_mb=float(
                getattr(settings_obj, "DINO_REFERENCE_MAX_DISK_CACHE_MB", 2048.0)
            ),
            heatmap_dir=(
                Path(str(getattr(settings_obj, "DINO_REFERENCE_HEATMAP_DIR")))
                if getattr(settings_obj, "DINO_REFERENCE_HEATMAP_DIR", None)
                else None
            ),
            persist_heatmaps=_boolish(
                getattr(settings_obj, "DINO_REFERENCE_PERSIST_HEATMAPS", False)
            ),
            device=str(getattr(settings_obj, "DINO_REFERENCE_DEVICE", "auto")),
        )


@dataclass(frozen=True)
class DINOPreparedImage:
    pixel_values: Any
    grid_hw: tuple[int, int]
    input_hw: tuple[int, int]


@dataclass(frozen=True)
class DINOEmbedding:
    cls: Any
    patches: Any
    grid_hw: tuple[int, int]
    input_hw: tuple[int, int]


@dataclass(frozen=True)
class DINOReferenceTile:
    box: NormalizedBox
    score: float
    percentile: float
    tile_index: int = 0
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DINOReferenceProposal:
    box: NormalizedBox
    score: float
    percentile: float
    proposal_mode: str
    tile_count: int
    tile_indices: tuple[int, ...]
    model_id: str
    confidence: float = 0.35
    source: str = DINO_REFERENCE_PROPOSAL_SOURCE
    scan_path: str | None = None
    reference_path: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_detection(self, image_width: int, image_height: int) -> dict[str, Any]:
        """Return the proposal in the dict shape consumed by detector stages."""
        confidence = _clamp01(self.confidence)
        return {
            "bbox": normalized_xyxy_to_pixel_xywh(self.box, image_width, image_height),
            "bbox_source_format": "normalized_xyxy",
            "bbox_original_norm_xyxy": [round(value, 6) for value in self.box],
            "confidence": confidence,
            "class_id": DINO_REFERENCE_CLASS_ID,
            "class_name": DINO_REFERENCE_CLASS_NAME,
            "source": self.source,
            "proposal_mode": self.proposal_mode,
            "proposal_only": True,
            "dino_model_id": self.model_id,
            "dino_anomaly_score": self.score,
            "dino_anomaly_percentile": self.percentile,
            "dino_tile_count": self.tile_count,
            "dino_tile_indices": list(self.tile_indices),
            "scan_path": self.scan_path,
            "clean_reference_path": self.reference_path,
            **dict(self.metadata),
        }


@dataclass(frozen=True)
class DINOReferenceAnomalyResult:
    enabled: bool
    status: str
    model_id: str
    proposals: list[DINOReferenceProposal] = field(default_factory=list)
    scan_path: str | None = None
    reference_path: str | None = None
    elapsed_ms: float = 0.0
    message: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @property
    def proposal_count(self) -> int:
        return len(self.proposals)

    def detections(self, image_width: int, image_height: int) -> list[dict[str, Any]]:
        detections: list[dict[str, Any]] = []
        for rank, proposal in enumerate(self.proposals, start=1):
            detection = proposal.to_detection(image_width, image_height)
            detection["dino_anomaly_rank"] = rank
            detections.append(detection)
        return detections


class DINOReferenceAnomalyService:
    """Feature-flagged DINO reference-delta proposal service."""

    def __init__(
        self,
        config: DINOReferenceAnomalyConfig | None = None,
        *,
        reference_embedding_cache: dict[str, Any] | None = None,
    ) -> None:
        self.config = config or DINOReferenceAnomalyConfig.from_settings()
        self._reference_embedding_cache: OrderedDict[str, Any] = OrderedDict(
            reference_embedding_cache or {}
        )
        self._enforce_memory_cache_limit()
        self._model: Any | None = None
        self._resolved_device: Any | None = None
        self._patch_size: int | None = None
        self._register_tokens: int | None = None
        self._last_inference_metadata: dict[str, Any] = {}
        if self.config.enabled and self.config.cache_dir is not None:
            self.config.cache_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_settings(cls, settings_obj: Any | None = None) -> "DINOReferenceAnomalyService":
        return cls(DINOReferenceAnomalyConfig.from_settings(settings_obj))

    @property
    def is_enabled(self) -> bool:
        return self.config.enabled

    async def propose(
        self,
        scan_path: str | Path,
        reference_path: str | Path | None = None,
        *,
        tiles: Sequence[DINOReferenceTile | Mapping[str, Any]] | None = None,
    ) -> DINOReferenceAnomalyResult:
        """Return DINO reference-delta proposals for a scan/reference pair.

        Passing `tiles` is the deterministic D1/D2 bridge used by tests and
        evals. When omitted, the service lazy-loads DINOv3 and runs the same
        tiled clean-vs-scan embedding delta path used in the D1 benchmark.
        """
        started = time.perf_counter()
        scan = Path(scan_path)

        if not self.config.enabled:
            return self._result("disabled", scan, reference_path, started, enabled=False)
        if not scan.exists():
            return self._result("missing_scan", scan, reference_path, started, message=f"scan not found: {scan}")
        if reference_path is None:
            return self._result("missing_reference", scan, None, started)

        reference = Path(reference_path)
        if not reference.exists():
            return self._result(
                "missing_reference_file",
                scan,
                reference,
                started,
                message=f"reference not found: {reference}",
            )

        try:
            self._last_inference_metadata = {}
            tiles = list(tiles) if tiles is not None else await self._infer_tiles(scan, reference)
        except DINOReferenceSkip as exc:
            return self._result(
                exc.status,
                scan,
                reference,
                started,
                message=exc.message,
                metadata=exc.metadata,
            )
        except Exception as exc:  # noqa: BLE001
            return self._result("model_error", scan, reference, started, message=str(exc))

        proposal_metadata = dict(self._last_inference_metadata)
        proposal_metadata.update(self._proposal_selection_metadata(tiles))
        tile_heat_map = self.tile_heat_records(tiles)
        if tile_heat_map:
            proposal_metadata["dino_tile_heat_map"] = tile_heat_map
        proposals = self.select_proposals(
            tiles,
            proposal_mode=self.config.proposal_mode,
            min_percentile=self.config.min_percentile,
            min_score=self.config.min_score,
            max_proposals=self.config.max_proposals_per_view,
            component_min_overlap=self.config.component_min_overlap,
            component_pad=self.config.component_pad,
            component_max_area=self.config.component_max_area,
            stitched_seed_score=self.config.stitched_seed_score,
            stitched_grow_score=self.config.stitched_grow_score,
            stitched_min_patches=self.config.stitched_min_patches,
            proposal_confidence=self.config.proposal_confidence,
            model_id=self.config.model_id,
            source=self.config.proposal_source,
            scan_path=str(scan),
            reference_path=str(reference),
        )
        return DINOReferenceAnomalyResult(
            enabled=True,
            status="ok",
            model_id=self.config.model_id,
            proposals=proposals,
            scan_path=str(scan),
            reference_path=str(reference),
            elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
            metadata=proposal_metadata,
        )

    def _proposal_selection_metadata(
        self,
        tiles: Sequence[DINOReferenceTile | Mapping[str, Any]],
    ) -> Mapping[str, Any]:
        if self.config.proposal_mode not in {
            "component",
            "patch_component",
            "stitched_patch_component",
        }:
            return {}
        typed_tiles = [self._coerce_tile(tile) for tile in tiles]
        candidates = [
            tile
            for tile in typed_tiles
            if (
                (
                    self.config.proposal_mode == "stitched_patch_component"
                    or tile.percentile >= self.config.min_percentile
                )
                and tile.score >= self.config.min_score
            )
        ]
        if not candidates:
            return {}

        effective = _effective_component_max_area(
            candidates,
            self.config.component_max_area,
            component_pad=self.config.component_pad,
        )
        configured = float(self.config.component_max_area)
        if effective <= configured:
            return {}
        return {
            "component_max_area_floor_applied": True,
            "component_max_area_configured": round(configured, 6),
            "component_max_area_effective": round(effective, 6),
            "reason": "single_tile_area_exceeded_component_max_area",
        }

    @classmethod
    def tile_heat_records(
        cls,
        tiles: Sequence[DINOReferenceTile | Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """Return the per-tile anomaly score map in a compact JSON shape."""
        records: list[dict[str, Any]] = []
        for tile in tiles:
            typed = cls._coerce_tile(tile)
            metadata = dict(typed.metadata or {})
            record: dict[str, Any] = {
                "tile_index": int(typed.tile_index),
                "box": [round(_clamp01(float(value)), 6) for value in typed.box],
                "score": float(typed.score),
                "percentile": float(typed.percentile),
            }
            for key in (
                "dino_patch_component",
                "dino_parent_tile_index",
                "dino_patch_index",
                "dino_patch_x",
                "dino_patch_y",
                "dino_patch_grid_w",
                "dino_patch_grid_h",
                "dino_stitched_cell",
                "dino_stitched_seed",
                "dino_stitched_row",
                "dino_stitched_col",
                "dino_stitched_grid_w",
                "dino_stitched_grid_h",
                "dino_stitched_cell_w",
                "dino_stitched_cell_h",
                "dino_parent_patch_index",
            ):
                if metadata.get(key) is not None:
                    record[key] = metadata[key]
            records.append(record)
        return records

    def reference_cache_key(self, reference_path: str | Path) -> str:
        reference = Path(reference_path)
        return f"{self.config.model_id}:{_file_sha256(reference)}"

    def get_cached_reference_embedding(self, reference_path: str | Path) -> Any | None:
        return self._get_cached_embedding(self.reference_cache_key(reference_path))

    def cache_reference_embedding(self, reference_path: str | Path, embedding: Any) -> str:
        cache_key = self.reference_cache_key(reference_path)
        self._cache_embedding(cache_key, embedding)
        return cache_key

    async def _infer_tiles(self, scan_path: Path, reference_path: Path) -> list[DINOReferenceTile]:
        import asyncio

        return await asyncio.to_thread(self._infer_tiles_sync, scan_path, reference_path)

    def _infer_tiles_sync(self, scan_path: Path, reference_path: Path) -> list[DINOReferenceTile]:
        clean = _open_rgb(reference_path)
        scan = _open_rgb(scan_path)
        align_meta: dict[str, Any] = {"method": "disabled", "matches": 0, "inliers": 0, "used": False}
        if self.config.align:
            scan, align_meta = self._align_scan_to_reference(scan_path, reference_path)
            if self.config.require_alignment and not bool(align_meta.get("used")):
                raise DINOReferenceSkip(
                    status=str(align_meta.get("status") or "alignment_failed"),
                    message=str(align_meta.get("reason") or "alignment did not meet quality gates"),
                    metadata=align_meta,
                )
        elif scan.size != clean.size:
            scan = scan.resize(clean.size)

        if scan.size != clean.size:
            scan = scan.resize(clean.size)

        model, device, patch_size, register_tokens = self._load_model()

        width, height = clean.size
        tile_boxes = _iter_tile_boxes(
            width,
            height,
            self.config.tile_size,
            self.config.tile_overlap,
        )
        reference_cache_key = self._reference_tile_cache_key(reference_path, tile_boxes, patch_size, register_tokens)
        clean_embeddings = self._get_cached_embedding(reference_cache_key)
        if clean_embeddings is None:
            clean_embeddings = [
                self._embed_image(
                    model,
                    device,
                    register_tokens,
                    self._prepare_image(clean.crop(box), patch_size),
                )
                for box in tile_boxes
            ]
            self._cache_embedding(reference_cache_key, clean_embeddings)

        scan_embeddings = [
            self._embed_image(
                model,
                device,
                register_tokens,
                self._prepare_image(
                    scan.crop(box),
                    patch_size,
                    target_hw=clean_embeddings[idx].input_hw,
                ),
            )
            for idx, box in enumerate(tile_boxes)
        ]

        if self.config.proposal_mode == "stitched_patch_component":
            return self._build_stitched_patch_delta_tiles(
                clean_embeddings=clean_embeddings,
                scan_embeddings=scan_embeddings,
                tile_boxes=tile_boxes,
                image_width=width,
                image_height=height,
                align_meta=align_meta,
                scan_path=scan_path,
                reference_path=reference_path,
                scan_image=scan,
            )

        if self.config.proposal_mode == "patch_component":
            return self._build_patch_delta_tiles(
                clean_embeddings=clean_embeddings,
                scan_embeddings=scan_embeddings,
                tile_boxes=tile_boxes,
                image_width=width,
                image_height=height,
                align_meta=align_meta,
            )

        scores = [
            _patch_p95(clean_embeddings[idx].patches, scan_embeddings[idx].patches)
            for idx in range(len(tile_boxes))
        ]
        sorted_scores = sorted(scores)
        tiles: list[DINOReferenceTile] = []
        for idx, (box, score) in enumerate(zip(tile_boxes, scores, strict=True)):
            x0, y0, x1, y1 = box
            tiles.append(
                DINOReferenceTile(
                    box=(x0 / width, y0 / height, x1 / width, y1 / height),
                    score=score,
                    percentile=_percentile_for_score(score, sorted_scores),
                    tile_index=idx,
                    metadata={
                        "dino_align_used": bool(align_meta.get("used")),
                        "dino_align_method": align_meta.get("method"),
                        "dino_align_matches": align_meta.get("matches", 0),
                        "dino_align_inliers": align_meta.get("inliers", 0),
                        "dino_align_inlier_ratio": align_meta.get("inlier_ratio", 0.0),
                        "dino_align_reprojection_error_median": align_meta.get(
                            "reprojection_error_median",
                            0.0,
                        ),
                        "dino_align_reprojection_error_rms": align_meta.get(
                            "reprojection_error_rms",
                            0.0,
                        ),
                        "dino_align_match_coverage": align_meta.get("match_coverage", 0.0),
                        "dino_align_quadrant_coverage": align_meta.get("quadrant_coverage", 0.0),
                        "dino_align_edge_coverage": align_meta.get("edge_coverage", 0.0),
                        "dino_tile_source_w": x1 - x0,
                        "dino_tile_source_h": y1 - y0,
                    },
                )
            )
        return tiles

    def _build_patch_delta_tiles(
        self,
        *,
        clean_embeddings: Sequence[DINOEmbedding],
        scan_embeddings: Sequence[DINOEmbedding],
        tile_boxes: Sequence[tuple[int, int, int, int]],
        image_width: int,
        image_height: int,
        align_meta: Mapping[str, Any],
    ) -> list[DINOReferenceTile]:
        records: list[tuple[int, NormalizedBox, float, dict[str, Any]]] = []
        scores: list[float] = []

        for tile_index, (tile_box, clean_embedding, scan_embedding) in enumerate(
            zip(tile_boxes, clean_embeddings, scan_embeddings, strict=True)
        ):
            patch_distances = _patch_distances(clean_embedding.patches, scan_embedding.patches)
            grid_h, grid_w = clean_embedding.grid_hw
            x0, y0, x1, y1 = tile_box
            tile_w = max(1, x1 - x0)
            tile_h = max(1, y1 - y0)
            for patch_index, score in enumerate(patch_distances):
                patch_y, patch_x = divmod(patch_index, grid_w)
                px0 = x0 + (patch_x / grid_w) * tile_w
                py0 = y0 + (patch_y / grid_h) * tile_h
                px1 = x0 + ((patch_x + 1) / grid_w) * tile_w
                py1 = y0 + ((patch_y + 1) / grid_h) * tile_h
                box = (
                    _clamp01(px0 / image_width),
                    _clamp01(py0 / image_height),
                    _clamp01(px1 / image_width),
                    _clamp01(py1 / image_height),
                )
                typed_score = float(score)
                patch_tile_index = (tile_index * 100_000) + patch_index
                metadata = {
                    "dino_patch_component": True,
                    "dino_parent_tile_index": tile_index,
                    "dino_patch_index": patch_index,
                    "dino_patch_x": patch_x,
                    "dino_patch_y": patch_y,
                    "dino_patch_grid_w": grid_w,
                    "dino_patch_grid_h": grid_h,
                    "dino_align_used": bool(align_meta.get("used")),
                    "dino_align_method": align_meta.get("method"),
                    "dino_align_matches": align_meta.get("matches", 0),
                    "dino_align_inliers": align_meta.get("inliers", 0),
                    "dino_align_inlier_ratio": align_meta.get("inlier_ratio", 0.0),
                    "dino_align_reprojection_error_median": align_meta.get(
                        "reprojection_error_median",
                        0.0,
                    ),
                    "dino_align_reprojection_error_rms": align_meta.get(
                        "reprojection_error_rms",
                        0.0,
                    ),
                    "dino_align_match_coverage": align_meta.get("match_coverage", 0.0),
                    "dino_align_quadrant_coverage": align_meta.get("quadrant_coverage", 0.0),
                    "dino_align_edge_coverage": align_meta.get("edge_coverage", 0.0),
                    "dino_tile_source_w": tile_w,
                    "dino_tile_source_h": tile_h,
                }
                records.append((patch_tile_index, box, typed_score, metadata))
                scores.append(typed_score)

        sorted_scores = sorted(scores)
        return [
            DINOReferenceTile(
                box=box,
                score=score,
                percentile=_percentile_for_score(score, sorted_scores),
                tile_index=patch_tile_index,
                metadata=metadata,
            )
            for patch_tile_index, box, score, metadata in records
        ]

    def _build_stitched_patch_delta_tiles(
        self,
        *,
        clean_embeddings: Sequence[DINOEmbedding],
        scan_embeddings: Sequence[DINOEmbedding],
        tile_boxes: Sequence[tuple[int, int, int, int]],
        image_width: int,
        image_height: int,
        align_meta: Mapping[str, Any],
        scan_path: Path,
        reference_path: Path,
        scan_image: Any,
    ) -> list[DINOReferenceTile]:
        import numpy as np

        patch_sizes_x: list[float] = []
        patch_sizes_y: list[float] = []
        patch_payloads: list[tuple[float, float, float, float, float, int, int]] = []

        for tile_index, (tile_box, clean_embedding, scan_embedding) in enumerate(
            zip(tile_boxes, clean_embeddings, scan_embeddings, strict=True)
        ):
            patch_distances = _patch_distances(clean_embedding.patches, scan_embedding.patches)
            grid_h, grid_w = clean_embedding.grid_hw
            x0, y0, x1, y1 = tile_box
            tile_w = max(1, x1 - x0)
            tile_h = max(1, y1 - y0)
            patch_sizes_x.append(tile_w / max(grid_w, 1))
            patch_sizes_y.append(tile_h / max(grid_h, 1))

            for patch_index, score in enumerate(patch_distances):
                patch_y, patch_x = divmod(patch_index, grid_w)
                px0 = x0 + (patch_x / grid_w) * tile_w
                py0 = y0 + (patch_y / grid_h) * tile_h
                px1 = x0 + ((patch_x + 1) / grid_w) * tile_w
                py1 = y0 + ((patch_y + 1) / grid_h) * tile_h
                typed_score = float(score)
                if not np.isfinite(typed_score):
                    continue
                patch_payloads.append((px0, py0, px1, py1, typed_score, tile_index, patch_index))

        if not patch_payloads:
            self._last_inference_metadata = {
                "dino_stitched_heatmap": {
                    "status": "empty",
                    "proposal_mode": "stitched_patch_component",
                }
            }
            return []

        cell_w = max(1, int(round(float(np.median(patch_sizes_x or [1.0])))))
        cell_h = max(1, int(round(float(np.median(patch_sizes_y or [1.0])))))
        grid_w = max(1, int(math.ceil(image_width / cell_w)))
        grid_h = max(1, int(math.ceil(image_height / cell_h)))
        heat = np.zeros((grid_h, grid_w), dtype=np.float32)
        parent_tile = np.full((grid_h, grid_w), -1, dtype=np.int32)
        parent_patch = np.full((grid_h, grid_w), -1, dtype=np.int32)

        for px0, py0, px1, py1, score, tile_index, patch_index in patch_payloads:
            gx0 = max(0, min(grid_w - 1, int(math.floor(px0 / cell_w))))
            gy0 = max(0, min(grid_h - 1, int(math.floor(py0 / cell_h))))
            gx1 = max(gx0 + 1, min(grid_w, int(math.ceil(px1 / cell_w))))
            gy1 = max(gy0 + 1, min(grid_h, int(math.ceil(py1 / cell_h))))
            current = heat[gy0:gy1, gx0:gx1]
            update_mask = score > current
            if not bool(update_mask.any()):
                continue
            current[update_mask] = score
            parent_tile_slice = parent_tile[gy0:gy1, gx0:gx1]
            parent_patch_slice = parent_patch[gy0:gy1, gx0:gx1]
            parent_tile_slice[update_mask] = int(tile_index)
            parent_patch_slice[update_mask] = int(patch_index)

        seed_threshold = max(float(self.config.stitched_seed_score), float(self.config.min_score))
        grow_threshold = max(float(self.config.stitched_grow_score), float(self.config.min_score))
        if seed_threshold < grow_threshold:
            seed_threshold = grow_threshold

        heat_values = [float(value) for value in heat.ravel() if float(value) > 0.0]
        sorted_scores = sorted(heat_values)
        artifact_metadata = self._persist_stitched_heatmap_artifacts(
            heat=heat,
            seed_threshold=seed_threshold,
            grow_threshold=grow_threshold,
            scan_path=scan_path,
            reference_path=reference_path,
            scan_image=scan_image,
        )
        hot_mask = heat >= grow_threshold
        seed_mask = heat >= seed_threshold
        self._last_inference_metadata = {
            "dino_stitched_heatmap": {
                "status": "ok",
                "proposal_mode": "stitched_patch_component",
                "grid_w": grid_w,
                "grid_h": grid_h,
                "cell_w": cell_w,
                "cell_h": cell_h,
                "max_score": float(heat.max()) if heat.size else 0.0,
                "grow_threshold": grow_threshold,
                "seed_threshold": seed_threshold,
                "hot_cell_count": int(hot_mask.sum()),
                "seed_cell_count": int(seed_mask.sum()),
                **artifact_metadata,
            }
        }

        tiles: list[DINOReferenceTile] = []
        for row, col in zip(*np.where(hot_mask), strict=True):
            x0 = (col * cell_w) / max(image_width, 1)
            y0 = (row * cell_h) / max(image_height, 1)
            x1 = min(image_width, (col + 1) * cell_w) / max(image_width, 1)
            y1 = min(image_height, (row + 1) * cell_h) / max(image_height, 1)
            score = float(heat[row, col])
            tile_index = 2_000_000_000 + (int(row) * grid_w) + int(col)
            tiles.append(
                DINOReferenceTile(
                    box=_normalize_box([x0, y0, x1, y1]),
                    score=score,
                    percentile=_percentile_for_score(score, sorted_scores),
                    tile_index=tile_index,
                    metadata={
                        "dino_stitched_cell": True,
                        "dino_stitched_seed": bool(seed_mask[row, col]),
                        "dino_stitched_row": int(row),
                        "dino_stitched_col": int(col),
                        "dino_stitched_grid_w": grid_w,
                        "dino_stitched_grid_h": grid_h,
                        "dino_stitched_cell_w": cell_w,
                        "dino_stitched_cell_h": cell_h,
                        "dino_parent_tile_index": int(parent_tile[row, col]),
                        "dino_parent_patch_index": int(parent_patch[row, col]),
                        "dino_align_used": bool(align_meta.get("used")),
                        "dino_align_method": align_meta.get("method"),
                        "dino_align_matches": align_meta.get("matches", 0),
                        "dino_align_inliers": align_meta.get("inliers", 0),
                        "dino_align_inlier_ratio": align_meta.get("inlier_ratio", 0.0),
                        "dino_align_reprojection_error_median": align_meta.get(
                            "reprojection_error_median",
                            0.0,
                        ),
                        "dino_align_reprojection_error_rms": align_meta.get(
                            "reprojection_error_rms",
                            0.0,
                        ),
                        "dino_align_match_coverage": align_meta.get("match_coverage", 0.0),
                        "dino_align_quadrant_coverage": align_meta.get("quadrant_coverage", 0.0),
                        "dino_align_edge_coverage": align_meta.get("edge_coverage", 0.0),
                    },
                )
            )
        return tiles

    def _persist_stitched_heatmap_artifacts(
        self,
        *,
        heat: Any,
        seed_threshold: float,
        grow_threshold: float,
        scan_path: Path,
        reference_path: Path,
        scan_image: Any,
    ) -> dict[str, Any]:
        if not self.config.persist_heatmaps or self.config.heatmap_dir is None:
            return {}
        try:
            import numpy as np
            from PIL import Image

            heatmap_dir = self.config.heatmap_dir
            heatmap_dir.mkdir(parents=True, exist_ok=True)
            identity = (
                f"{scan_path}:{scan_path.stat().st_mtime_ns}:"
                f"{reference_path}:{reference_path.stat().st_mtime_ns}:"
                f"{self.config.model_id}:{self.config.tile_size}:{self.config.tile_overlap}"
            )
            digest = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:16]
            stem = f"{scan_path.stem}_{digest}"
            npy_path = heatmap_dir / f"{stem}.npy"
            png_path = heatmap_dir / f"{stem}.png"

            np.save(npy_path, heat.astype("float32"))
            max_score = float(np.max(heat)) if heat.size else 0.0
            if max_score > 0:
                normalized = np.clip((heat / max_score) * 255.0, 0, 255).astype("uint8")
            else:
                normalized = np.zeros_like(heat, dtype="uint8")
            alpha = Image.fromarray(normalized, mode="L").resize(scan_image.size)
            base = scan_image.convert("RGBA")
            overlay = Image.new("RGBA", base.size, (255, 0, 0, 0))
            overlay.putalpha(alpha.point(lambda value: int(value * 0.55)))
            Image.alpha_composite(base, overlay).save(png_path)
            return {
                "heatmap_npy_path": str(npy_path),
                "heatmap_png_path": str(png_path),
                "heatmap_seed_threshold": seed_threshold,
                "heatmap_grow_threshold": grow_threshold,
            }
        except Exception as exc:  # noqa: BLE001
            return {"heatmap_artifact_error": str(exc)}

    def _reference_tile_cache_key(
        self,
        reference_path: Path,
        tile_boxes: Sequence[tuple[int, int, int, int]],
        patch_size: int,
        register_tokens: int,
    ) -> str:
        boxes_hash = hashlib.sha256(repr(tuple(tile_boxes)).encode("utf-8")).hexdigest()[:16]
        return (
            f"{self.reference_cache_key(reference_path)}:"
            f"image={self.config.image_size}:tile={self.config.tile_size}:"
            f"overlap={self.config.tile_overlap}:patch={patch_size}:"
            f"register={register_tokens}:boxes={boxes_hash}"
        )

    def _cache_file_for_key(self, cache_key: str) -> Path | None:
        if self.config.cache_dir is None:
            return None
        key_hash = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()
        return self.config.cache_dir / f"{key_hash}.npz"

    def _get_cached_embedding(self, cache_key: str) -> Any | None:
        cached = self._reference_embedding_cache.get(cache_key)
        if cached is not None:
            self._reference_embedding_cache.move_to_end(cache_key)
            return cached

        cache_path = self._cache_file_for_key(cache_key)
        if cache_path is None or not cache_path.exists():
            return None

        try:
            value = self._read_disk_cache(cache_path, cache_key)
            if value is None:
                return None
        except Exception:  # noqa: BLE001
            return None

        self._remember_cached_embedding(cache_key, value)
        return value

    def _cache_embedding(self, cache_key: str, embedding: Any) -> None:
        self._remember_cached_embedding(cache_key, embedding)

        cache_path = self._cache_file_for_key(cache_key)
        if cache_path is None:
            return
        disk_payload = self._disk_cache_payload(cache_key, embedding)
        if disk_payload is None:
            return

        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "wb",
                dir=cache_path.parent,
                prefix=f".{cache_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_name = handle.name
                import numpy as np

                np.savez_compressed(handle, **disk_payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, cache_path)
            self._enforce_disk_cache_limit()
        except Exception:  # noqa: BLE001
            if tmp_name is not None:
                try:
                    Path(tmp_name).unlink(missing_ok=True)
                except OSError:
                    pass

    def _remember_cached_embedding(self, cache_key: str, embedding: Any) -> None:
        if self.config.max_memory_cache_entries <= 0:
            self._reference_embedding_cache.clear()
            return
        self._reference_embedding_cache[cache_key] = embedding
        self._reference_embedding_cache.move_to_end(cache_key)
        self._enforce_memory_cache_limit()

    def _enforce_memory_cache_limit(self) -> None:
        max_entries = max(0, int(self.config.max_memory_cache_entries))
        while len(self._reference_embedding_cache) > max_entries:
            self._reference_embedding_cache.popitem(last=False)

    def _enforce_disk_cache_limit(self) -> None:
        cache_dir = self.config.cache_dir
        if cache_dir is None:
            return
        try:
            max_mb = float(self.config.max_disk_cache_mb)
        except (TypeError, ValueError):
            return
        if max_mb <= 0:
            return
        max_bytes = int(max_mb * 1024 * 1024)
        if max_bytes <= 0:
            return

        try:
            files = [
                (path, path.stat())
                for path in cache_dir.glob("*.npz")
                if path.is_file()
            ]
        except OSError:
            return
        total_bytes = sum(stat.st_size for _, stat in files)
        if total_bytes <= max_bytes:
            return

        files.sort(key=lambda item: (item[1].st_mtime_ns, item[0].name))
        for path, stat in files:
            if total_bytes <= max_bytes or len(files) <= 1:
                break
            try:
                path.unlink()
            except OSError:
                continue
            total_bytes -= stat.st_size
            files = files[1:]

    def _disk_cache_payload(self, cache_key: str, embedding: Any) -> dict[str, Any] | None:
        import numpy as np

        metadata = {
            "schema": DINO_REFERENCE_CACHE_SCHEMA,
            "cache_key": cache_key,
            "created_at": time.time(),
        }
        if isinstance(embedding, DINOEmbedding):
            metadata.update(
                {
                    "kind": "dino_embedding",
                    "grid_hw": list(embedding.grid_hw),
                    "input_hw": list(embedding.input_hw),
                }
            )
            return {
                "metadata": np.array(json.dumps(metadata)),
                "cls": np.asarray(embedding.cls),
                "patches": np.asarray(embedding.patches),
            }

        if isinstance(embedding, list) and all(isinstance(item, DINOEmbedding) for item in embedding):
            metadata.update(
                {
                    "kind": "dino_embedding_list",
                    "items": [
                        {
                            "grid_hw": list(item.grid_hw),
                            "input_hw": list(item.input_hw),
                        }
                        for item in embedding
                    ],
                }
            )
            payload: dict[str, Any] = {"metadata": np.array(json.dumps(metadata))}
            for index, item in enumerate(embedding):
                payload[f"cls_{index}"] = np.asarray(item.cls)
                payload[f"patches_{index}"] = np.asarray(item.patches)
            return payload

        try:
            encoded = json.dumps(embedding)
        except (TypeError, ValueError):
            return None
        metadata["kind"] = "json"
        return {
            "metadata": np.array(json.dumps(metadata)),
            "json": np.array(encoded),
        }

    def _read_disk_cache(self, cache_path: Path, cache_key: str) -> Any | None:
        import numpy as np

        with np.load(cache_path, allow_pickle=False) as payload:
            metadata = json.loads(str(payload["metadata"].item()))
            if (
                metadata.get("schema") != DINO_REFERENCE_CACHE_SCHEMA
                or metadata.get("cache_key") != cache_key
            ):
                return None
            kind = metadata.get("kind")
            if kind == "dino_embedding":
                return DINOEmbedding(
                    cls=payload["cls"],
                    patches=payload["patches"],
                    grid_hw=tuple(metadata["grid_hw"]),
                    input_hw=tuple(metadata["input_hw"]),
                )
            if kind == "dino_embedding_list":
                return [
                    DINOEmbedding(
                        cls=payload[f"cls_{index}"],
                        patches=payload[f"patches_{index}"],
                        grid_hw=tuple(item["grid_hw"]),
                        input_hw=tuple(item["input_hw"]),
                    )
                    for index, item in enumerate(metadata["items"])
                ]
            if kind == "json":
                return json.loads(str(payload["json"].item()))
        return None

    def _load_model(self) -> tuple[Any, Any, int, int]:
        if self._model is not None:
            assert self._resolved_device is not None
            assert self._patch_size is not None
            assert self._register_tokens is not None
            return self._model, self._resolved_device, self._patch_size, self._register_tokens

        try:
            import torch
            from transformers import AutoModel
        except ImportError as exc:
            raise RuntimeError(
                "DINO runtime dependencies are unavailable. Install requirements-training.txt."
            ) from exc

        device = self._choose_device(torch)
        model = AutoModel.from_pretrained(self.config.model_id)
        model = model.to(device).eval()
        self._model = model
        self._resolved_device = device
        self._patch_size = self._model_patch_size(model)
        self._register_tokens = self._model_register_tokens(model)
        return model, device, self._patch_size, self._register_tokens

    def _choose_device(self, torch_module: Any) -> Any:
        requested = (self.config.device or "auto").lower()
        if requested != "auto":
            return torch_module.device(requested)
        if getattr(torch_module.backends, "mps", None) and torch_module.backends.mps.is_available():
            return torch_module.device("mps")
        if torch_module.cuda.is_available():
            return torch_module.device("cuda")
        return torch_module.device("cpu")

    @staticmethod
    def _model_patch_size(model: Any) -> int:
        patch_size = getattr(model.config, "patch_size", 16)
        if isinstance(patch_size, (list, tuple)):
            return int(patch_size[0])
        return int(patch_size)

    @staticmethod
    def _model_register_tokens(model: Any) -> int:
        return int(getattr(model.config, "num_register_tokens", 0) or 0)

    def _prepare_image(
        self,
        image: Any,
        patch_size: int,
        target_hw: tuple[int, int] | None = None,
    ) -> DINOPreparedImage:
        import numpy as np
        import torch

        if target_hw is None:
            width, height = image.size
            scale = self.config.image_size / max(width, height)
            if not self.config.allow_upscale:
                scale = min(scale, 1.0)
            target_h = _round_to_multiple(height * scale, patch_size)
            target_w = _round_to_multiple(width * scale, patch_size)
        else:
            target_h, target_w = target_hw

        resized = image.resize((target_w, target_h))
        array = np.asarray(resized, dtype=np.float32) / 255.0
        tensor = torch.from_numpy(array).permute(2, 0, 1)
        mean = torch.tensor(IMAGE_MEAN, dtype=torch.float32).view(3, 1, 1)
        std = torch.tensor(IMAGE_STD, dtype=torch.float32).view(3, 1, 1)
        tensor = (tensor - mean) / std
        return DINOPreparedImage(
            pixel_values=tensor,
            grid_hw=(target_h // patch_size, target_w // patch_size),
            input_hw=(target_h, target_w),
        )

    @staticmethod
    def _embed_image(
        model: Any,
        device: Any,
        register_tokens: int,
        prepared: DINOPreparedImage,
    ) -> DINOEmbedding:
        import torch

        pixel_values = prepared.pixel_values.unsqueeze(0).to(device)
        with torch.inference_mode():
            outputs = model(pixel_values=pixel_values)
        hidden = outputs.last_hidden_state.detach().float().cpu().numpy()[0]
        cls = hidden[0]
        patches = hidden[1 + register_tokens :]
        expected_patches = prepared.grid_hw[0] * prepared.grid_hw[1]
        if len(patches) != expected_patches:
            raise ValueError(
                f"expected {expected_patches} patches for grid {prepared.grid_hw}, got {len(patches)}"
            )
        return DINOEmbedding(
            cls=cls,
            patches=patches,
            grid_hw=prepared.grid_hw,
            input_hw=prepared.input_hw,
        )

    def _align_scan_to_reference(self, scan_path: Path, reference_path: Path) -> tuple[Any, dict[str, Any]]:
        try:
            import cv2
            import numpy as np
            from PIL import Image
        except ImportError:
            return _open_rgb(scan_path), self._alignment_failed("opencv_unavailable")

        clean = cv2.imread(str(reference_path), cv2.IMREAD_COLOR)
        scan = cv2.imread(str(scan_path), cv2.IMREAD_COLOR)
        if clean is None or scan is None:
            return _open_rgb(scan_path), self._alignment_failed("image_decode_failed", method="none")

        clean_gray = cv2.cvtColor(clean, cv2.COLOR_BGR2GRAY)
        scan_gray = cv2.cvtColor(scan, cv2.COLOR_BGR2GRAY)
        orb = cv2.ORB_create(nfeatures=5000, scaleFactor=1.2, nlevels=12)
        kp1, des1 = orb.detectAndCompute(scan_gray, None)
        kp2, des2 = orb.detectAndCompute(clean_gray, None)
        if des1 is None or des2 is None or len(kp1) < 10 or len(kp2) < 10:
            return _open_rgb(scan_path), self._alignment_failed("insufficient_keypoints")

        matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
        matches = matcher.knnMatch(des1, des2, k=2)
        good = []
        for item in matches:
            if len(item) == 2:
                m, n = item
                if m.distance < 0.75 * n.distance:
                    good.append(m)
        if len(good) < 10:
            return _open_rgb(scan_path), {
                "method": "orb_homography",
                "matches": len(good),
                "inliers": 0,
                "used": False,
                "status": "alignment_failed",
                "reason": "insufficient_matches",
            }

        src = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
        dst = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
        homography, mask = cv2.findHomography(src, dst, cv2.RANSAC, 5.0)
        inliers = int(mask.sum()) if mask is not None else 0
        if homography is None or inliers < 8:
            return _open_rgb(scan_path), {
                "method": "orb_homography",
                "matches": len(good),
                "inliers": inliers,
                "used": False,
                "status": "alignment_failed",
                "reason": "homography_failed",
            }

        align_meta = self._alignment_quality_metadata(
            src=src,
            dst=dst,
            homography=homography,
            mask=mask,
            match_count=len(good),
            inlier_count=inliers,
            image_width=clean.shape[1],
            image_height=clean.shape[0],
        )
        if align_meta["status"] != "ok":
            return _open_rgb(scan_path), align_meta

        height, width = clean.shape[:2]
        aligned = cv2.warpPerspective(
            scan,
            homography,
            (width, height),
            flags=cv2.INTER_LANCZOS4,
            borderMode=cv2.BORDER_REFLECT_101,
        )
        rgb = cv2.cvtColor(aligned, cv2.COLOR_BGR2RGB)
        return Image.fromarray(rgb), {
            **align_meta,
            "used": True,
        }

    @staticmethod
    def _alignment_failed(reason: str, *, method: str = "orb_homography") -> dict[str, Any]:
        return {
            "method": method,
            "matches": 0,
            "inliers": 0,
            "inlier_ratio": 0.0,
            "reprojection_error_median": 0.0,
            "reprojection_error_rms": 0.0,
            "quadrant_coverage": 0.0,
            "edge_coverage": 0.0,
            "match_coverage": 0.0,
            "used": False,
            "status": "alignment_failed",
            "reason": reason,
        }

    def _alignment_quality_metadata(
        self,
        *,
        src: Any,
        dst: Any,
        homography: Any,
        mask: Any,
        match_count: int,
        inlier_count: int,
        image_width: int,
        image_height: int,
    ) -> dict[str, Any]:
        import numpy as np

        projected = cv2_perspective_transform(src, homography)
        errors = np.linalg.norm((projected - dst).reshape(-1, 2), axis=1)
        inlier_mask = mask.ravel().astype(bool) if mask is not None else np.ones(len(errors), dtype=bool)
        inlier_errors = errors[inlier_mask]
        median_error = float(np.median(inlier_errors)) if len(inlier_errors) else float("inf")
        rms_error = float(np.sqrt(np.mean(np.square(inlier_errors)))) if len(inlier_errors) else float("inf")
        inlier_ratio = float(inlier_count / match_count) if match_count else 0.0

        inlier_points = dst.reshape(-1, 2)[inlier_mask]
        quadrant_coverage = _point_quadrant_coverage(inlier_points, image_width, image_height)
        edge_coverage = _point_edge_coverage(inlier_points, image_width, image_height)
        bbox_coverage = _point_bbox_coverage(inlier_points, image_width, image_height)
        match_coverage = max(quadrant_coverage, edge_coverage)

        status = "ok"
        reason = None
        if inlier_ratio < self.config.min_inlier_ratio:
            status = "alignment_low_quality"
            reason = "inlier_ratio_below_min"
        elif median_error > self.config.max_reprojection_error:
            status = "alignment_low_quality"
            reason = "reprojection_error_above_max"
        elif match_coverage < self.config.min_match_coverage:
            status = "alignment_low_quality"
            reason = "match_coverage_below_min"

        return {
            "method": "orb_homography",
            "matches": match_count,
            "inliers": inlier_count,
            "inlier_ratio": round(inlier_ratio, 6),
            "reprojection_error_median": round(median_error, 6),
            "reprojection_error_rms": round(rms_error, 6),
            "quadrant_coverage": round(quadrant_coverage, 6),
            "edge_coverage": round(edge_coverage, 6),
            "bbox_coverage": round(bbox_coverage, 6),
            "match_coverage": round(match_coverage, 6),
            "used": status == "ok",
            "status": status,
            "reason": reason,
        }

    def _result(
        self,
        status: str,
        scan_path: Path,
        reference_path: str | Path | None,
        started: float,
        *,
        enabled: bool | None = None,
        message: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> DINOReferenceAnomalyResult:
        return DINOReferenceAnomalyResult(
            enabled=self.config.enabled if enabled is None else enabled,
            status=status,
            model_id=self.config.model_id,
            scan_path=str(scan_path),
            reference_path=str(reference_path) if reference_path is not None else None,
            elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
            message=message,
            metadata=dict(metadata or {}),
        )

    @classmethod
    def select_proposals(
        cls,
        tiles: Sequence[DINOReferenceTile | Mapping[str, Any]],
        *,
        proposal_mode: str,
        min_percentile: float,
        min_score: float = 0.0,
        max_proposals: int = 0,
        component_min_overlap: float = 0.45,
        component_pad: float = 0.0,
        component_max_area: float = 1.0,
        stitched_seed_score: float = 0.08,
        stitched_grow_score: float = 0.02,
        stitched_min_patches: int = 2,
        proposal_confidence: float = 0.35,
        model_id: str = DEFAULT_DINO_REFERENCE_MODEL_ID,
        source: str = DINO_REFERENCE_PROPOSAL_SOURCE,
        scan_path: str | None = None,
        reference_path: str | None = None,
    ) -> list[DINOReferenceProposal]:
        typed_tiles = [cls._coerce_tile(tile) for tile in tiles]
        typed_tiles.sort(key=lambda tile: (tile.percentile, tile.score), reverse=True)
        if proposal_mode == "raw_tile":
            return cls._select_raw_tile_proposals(
                typed_tiles,
                min_percentile=min_percentile,
                min_score=min_score,
                max_proposals=max_proposals,
                proposal_confidence=proposal_confidence,
                model_id=model_id,
                source=source,
                scan_path=scan_path,
                reference_path=reference_path,
            )
        if proposal_mode == "component":
            return cls._select_component_proposals(
                typed_tiles,
                min_percentile=min_percentile,
                min_score=min_score,
                max_proposals=max_proposals,
                component_min_overlap=component_min_overlap,
                component_pad=component_pad,
                component_max_area=component_max_area,
                proposal_confidence=proposal_confidence,
                model_id=model_id,
                source=source,
                scan_path=scan_path,
                reference_path=reference_path,
            )
        if proposal_mode == "patch_component":
            return cls._select_patch_component_proposals(
                typed_tiles,
                min_percentile=min_percentile,
                min_score=min_score,
                max_proposals=max_proposals,
                component_pad=component_pad,
                component_max_area=component_max_area,
                proposal_confidence=proposal_confidence,
                model_id=model_id,
                source=source,
                scan_path=scan_path,
                reference_path=reference_path,
            )
        if proposal_mode == "stitched_patch_component":
            return cls._select_stitched_patch_component_proposals(
                typed_tiles,
                min_score=min_score,
                max_proposals=max_proposals,
                component_pad=component_pad,
                component_max_area=component_max_area,
                stitched_seed_score=stitched_seed_score,
                stitched_grow_score=stitched_grow_score,
                stitched_min_patches=stitched_min_patches,
                proposal_confidence=proposal_confidence,
                model_id=model_id,
                source=source,
                scan_path=scan_path,
                reference_path=reference_path,
            )
        raise ValueError(f"unknown DINO proposal mode: {proposal_mode}")

    @staticmethod
    def _coerce_tile(tile: DINOReferenceTile | Mapping[str, Any]) -> DINOReferenceTile:
        if isinstance(tile, DINOReferenceTile):
            return tile
        box = tile.get("box") or tile.get("bbox_norm") or tile.get("bbox")
        if isinstance(box, str):
            box = [float(part.strip()) for part in box.replace('"', "").split(",") if part.strip()]
        if box is None:
            box = [tile["x0"], tile["y0"], tile["x1"], tile["y1"]]
        return DINOReferenceTile(
            box=_normalize_box([float(value) for value in box]),
            score=float(tile.get("score", tile.get("patch_p95", 0.0))),
            percentile=float(tile.get("percentile", 0.0)),
            tile_index=int(tile.get("tile_index", 0)),
            metadata={k: v for k, v in tile.items() if k not in {"box", "bbox", "bbox_norm"}},
        )

    @staticmethod
    def _select_raw_tile_proposals(
        tiles: Sequence[DINOReferenceTile],
        *,
        min_percentile: float,
        min_score: float,
        max_proposals: int,
        proposal_confidence: float,
        model_id: str,
        source: str,
        scan_path: str | None,
        reference_path: str | None,
    ) -> list[DINOReferenceProposal]:
        selected = [
            tile
            for tile in tiles
            if tile.percentile >= min_percentile and tile.score >= min_score
        ]
        if max_proposals > 0:
            selected = selected[:max_proposals]
        return [
            DINOReferenceProposal(
                box=tile.box,
                score=tile.score,
                percentile=tile.percentile,
                proposal_mode="raw_tile",
                tile_count=1,
                tile_indices=(tile.tile_index,),
                model_id=model_id,
                confidence=proposal_confidence,
                source=source,
                scan_path=scan_path,
                reference_path=reference_path,
                metadata=tile.metadata,
            )
            for tile in selected
        ]

    @staticmethod
    def _select_component_proposals(
        tiles: Sequence[DINOReferenceTile],
        *,
        min_percentile: float,
        min_score: float,
        max_proposals: int,
        component_min_overlap: float,
        component_pad: float,
        component_max_area: float,
        proposal_confidence: float,
        model_id: str,
        source: str,
        scan_path: str | None,
        reference_path: str | None,
    ) -> list[DINOReferenceProposal]:
        candidates = [
            tile
            for tile in tiles
            if tile.percentile >= min_percentile and tile.score >= min_score
        ]
        effective_component_max_area = _effective_component_max_area(
            candidates,
            component_max_area,
            component_pad=component_pad,
        )
        visited: set[int] = set()
        components: list[list[DINOReferenceTile]] = []

        for index, tile in enumerate(candidates):
            if index in visited:
                continue
            visited.add(index)
            queue = [index]
            component = [tile]
            while queue:
                current_index = queue.pop()
                current_box = candidates[current_index].box
                for other_index, other in enumerate(candidates):
                    if other_index in visited:
                        continue
                    if overlap_over_min_area(current_box, other.box) >= component_min_overlap:
                        proposed_box = union_box(
                            [candidate.box for candidate in component] + [other.box],
                            pad=component_pad,
                        )
                        if box_area(proposed_box) > effective_component_max_area:
                            continue
                        visited.add(other_index)
                        queue.append(other_index)
                        component.append(other)
            components.append(component)

        proposals: list[DINOReferenceProposal] = []
        for component in components:
            best_tile = max(component, key=lambda tile: (tile.percentile, tile.score))
            tile_indices = tuple(sorted(tile.tile_index for tile in component))
            component_box = union_box([tile.box for tile in component], pad=component_pad)
            if box_area(component_box) > effective_component_max_area:
                continue
            proposals.append(
                DINOReferenceProposal(
                    box=component_box,
                    score=max(tile.score for tile in component),
                    percentile=max(tile.percentile for tile in component),
                    proposal_mode="component",
                    tile_count=len(component),
                    tile_indices=tile_indices,
                    model_id=model_id,
                    confidence=proposal_confidence,
                    source=source,
                    scan_path=scan_path,
                    reference_path=reference_path,
                    metadata={
                        "best_tile_index": best_tile.tile_index,
                        "dino_component_pad": component_pad,
                    },
                )
            )

        proposals.sort(
            key=lambda proposal: (proposal.percentile, proposal.score, proposal.tile_count),
            reverse=True,
        )
        if max_proposals > 0:
            proposals = proposals[:max_proposals]
        return proposals

    @staticmethod
    def _select_patch_component_proposals(
        tiles: Sequence[DINOReferenceTile],
        *,
        min_percentile: float,
        min_score: float,
        max_proposals: int,
        component_pad: float,
        component_max_area: float,
        proposal_confidence: float,
        model_id: str,
        source: str,
        scan_path: str | None,
        reference_path: str | None,
    ) -> list[DINOReferenceProposal]:
        candidates = [
            tile
            for tile in tiles
            if tile.percentile >= min_percentile and tile.score >= min_score
        ]
        effective_component_max_area = _effective_component_max_area(
            candidates,
            component_max_area,
            component_pad=component_pad,
        )
        visited: set[int] = set()
        components: list[list[DINOReferenceTile]] = []
        gap = 0.001

        for index, tile in enumerate(candidates):
            if index in visited:
                continue
            visited.add(index)
            queue = [index]
            component = [tile]
            while queue:
                current_index = queue.pop()
                current_box = candidates[current_index].box
                for other_index, other in enumerate(candidates):
                    if other_index in visited:
                        continue
                    if boxes_touch_or_overlap(current_box, other.box, gap=gap):
                        proposed_box = union_box(
                            [candidate.box for candidate in component] + [other.box],
                            pad=component_pad,
                        )
                        if box_area(proposed_box) > effective_component_max_area:
                            continue
                        visited.add(other_index)
                        queue.append(other_index)
                        component.append(other)
            components.append(component)

        proposals: list[DINOReferenceProposal] = []
        for component in components:
            best_patch = max(component, key=lambda tile: (tile.percentile, tile.score))
            patch_ids = tuple(sorted(tile.tile_index for tile in component))
            component_box = union_box([tile.box for tile in component], pad=component_pad)
            if box_area(component_box) > effective_component_max_area:
                continue
            parent_tiles = sorted(
                {
                    int(tile.metadata["dino_parent_tile_index"])
                    for tile in component
                    if "dino_parent_tile_index" in tile.metadata
                }
            )
            proposals.append(
                DINOReferenceProposal(
                    box=component_box,
                    score=max(tile.score for tile in component),
                    percentile=max(tile.percentile for tile in component),
                    proposal_mode="patch_component",
                    tile_count=len(component),
                    tile_indices=patch_ids,
                    model_id=model_id,
                    confidence=proposal_confidence,
                    source=source,
                    scan_path=scan_path,
                    reference_path=reference_path,
                    metadata={
                        "best_patch_index": best_patch.tile_index,
                        "dino_patch_count": len(component),
                        "dino_parent_tile_indices": parent_tiles,
                        "dino_component_pad": component_pad,
                    },
                )
            )

        proposals.sort(
            key=lambda proposal: (proposal.percentile, proposal.score, proposal.tile_count),
            reverse=True,
        )
        if max_proposals > 0:
            proposals = proposals[:max_proposals]
        return proposals

    @staticmethod
    def _select_stitched_patch_component_proposals(
        tiles: Sequence[DINOReferenceTile],
        *,
        min_score: float,
        max_proposals: int,
        component_pad: float,
        component_max_area: float,
        stitched_seed_score: float,
        stitched_grow_score: float,
        stitched_min_patches: int,
        proposal_confidence: float,
        model_id: str,
        source: str,
        scan_path: str | None,
        reference_path: str | None,
    ) -> list[DINOReferenceProposal]:
        grow_threshold = max(0.0, float(min_score), float(stitched_grow_score))
        seed_threshold = max(float(stitched_seed_score), grow_threshold)
        min_patches = max(1, int(stitched_min_patches))
        candidates = [
            tile
            for tile in tiles
            if tile.score >= grow_threshold
            and bool(tile.metadata.get("dino_stitched_cell"))
        ]
        if not candidates:
            return []

        by_coord: dict[tuple[int, int], DINOReferenceTile] = {}
        for tile in candidates:
            try:
                row = int(tile.metadata["dino_stitched_row"])
                col = int(tile.metadata["dino_stitched_col"])
            except (KeyError, TypeError, ValueError):
                continue
            existing = by_coord.get((row, col))
            if existing is None or tile.score > existing.score:
                by_coord[(row, col)] = tile

        components = DINOReferenceAnomalyService._stitched_connected_components(
            by_coord,
            seed_threshold=seed_threshold,
        )

        max_area = max(0.0, float(component_max_area))
        proposals: list[DINOReferenceProposal] = []
        for component in components:
            if len(component) < min_patches:
                continue
            if not any(
                tile.score >= seed_threshold
                or bool(tile.metadata.get("dino_stitched_seed"))
                for tile in component
            ):
                continue
            best_cell = max(component, key=lambda tile: (tile.score, tile.percentile))
            component_box = union_box([tile.box for tile in component], pad=component_pad)
            if max_area > 0 and box_area(component_box) > max_area:
                continue
            parent_tiles = DINOReferenceAnomalyService._parent_tile_indices(component)
            tile_indices = tuple(sorted(tile.tile_index for tile in component))
            proposals.append(
                DINOReferenceProposal(
                    box=component_box,
                    score=max(tile.score for tile in component),
                    percentile=max(tile.percentile for tile in component),
                    proposal_mode="stitched_patch_component",
                    tile_count=len(component),
                    tile_indices=tile_indices,
                    model_id=model_id,
                    confidence=proposal_confidence,
                    source=source,
                    scan_path=scan_path,
                    reference_path=reference_path,
                    metadata={
                        "best_stitched_cell_index": best_cell.tile_index,
                        "dino_stitched_cell_count": len(component),
                        "dino_stitched_seed_score": seed_threshold,
                        "dino_stitched_grow_score": grow_threshold,
                        "dino_stitched_min_patches": min_patches,
                        "dino_parent_tile_indices": parent_tiles,
                        "dino_component_pad": component_pad,
                    },
                )
            )

        proposals.sort(
            key=lambda proposal: (proposal.score, proposal.percentile, proposal.tile_count),
            reverse=True,
        )
        if max_proposals > 0:
            proposals = proposals[:max_proposals]
        return proposals

    @staticmethod
    def _stitched_connected_components(
        by_coord: Mapping[tuple[int, int], DINOReferenceTile],
        *,
        seed_threshold: float,
    ) -> list[list[DINOReferenceTile]]:
        try:
            import cv2
            import numpy as np

            grid_h = max(
                max((row for row, _ in by_coord), default=0) + 1,
                max(
                    (
                        int(tile.metadata.get("dino_stitched_grid_h", 0))
                        for tile in by_coord.values()
                    ),
                    default=0,
                ),
            )
            grid_w = max(
                max((col for _, col in by_coord), default=0) + 1,
                max(
                    (
                        int(tile.metadata.get("dino_stitched_grid_w", 0))
                        for tile in by_coord.values()
                    ),
                    default=0,
                ),
            )
            hot_mask = np.zeros((grid_h, grid_w), dtype=np.uint8)
            seed_mask = np.zeros((grid_h, grid_w), dtype=np.uint8)
            for (row, col), tile in by_coord.items():
                hot_mask[row, col] = 1
                if tile.score >= seed_threshold or bool(tile.metadata.get("dino_stitched_seed")):
                    seed_mask[row, col] = 1

            label_count, labels, stats, _ = cv2.connectedComponentsWithStats(
                hot_mask,
                connectivity=8,
            )
            components: list[list[DINOReferenceTile]] = []
            for label in range(1, label_count):
                if stats[label, cv2.CC_STAT_AREA] <= 0:
                    continue
                if not bool(np.any(seed_mask[labels == label])):
                    continue
                coords = np.argwhere(labels == label)
                components.append(
                    [
                        by_coord[(int(row), int(col))]
                        for row, col in coords
                        if (int(row), int(col)) in by_coord
                    ]
                )
            return components
        except Exception:  # noqa: BLE001
            return DINOReferenceAnomalyService._stitched_connected_components_fallback(
                by_coord,
            )

    @staticmethod
    def _stitched_connected_components_fallback(
        by_coord: Mapping[tuple[int, int], DINOReferenceTile],
    ) -> list[list[DINOReferenceTile]]:
        visited: set[tuple[int, int]] = set()
        components: list[list[DINOReferenceTile]] = []
        for coord, tile in by_coord.items():
            if coord in visited:
                continue
            visited.add(coord)
            queue = [coord]
            component = [tile]
            while queue:
                row, col = queue.pop()
                for d_row in (-1, 0, 1):
                    for d_col in (-1, 0, 1):
                        if d_row == 0 and d_col == 0:
                            continue
                        neighbor = (row + d_row, col + d_col)
                        if neighbor in visited or neighbor not in by_coord:
                            continue
                        visited.add(neighbor)
                        queue.append(neighbor)
                        component.append(by_coord[neighbor])
            components.append(component)
        return components

    @staticmethod
    def _parent_tile_indices(component: Sequence[DINOReferenceTile]) -> list[int]:
        parent_tiles: set[int] = set()
        for tile in component:
            try:
                parent_index = int(tile.metadata.get("dino_parent_tile_index", -1))
            except (TypeError, ValueError):
                continue
            if parent_index >= 0:
                parent_tiles.add(parent_index)
        return sorted(parent_tiles)

_DINO_REFERENCE_ANOMALY_SERVICE: DINOReferenceAnomalyService | None = None
_DINO_REFERENCE_ANOMALY_SERVICE_LOCK = threading.Lock()


def get_dino_reference_anomaly_service() -> DINOReferenceAnomalyService:
    global _DINO_REFERENCE_ANOMALY_SERVICE
    if _DINO_REFERENCE_ANOMALY_SERVICE is None:
        with _DINO_REFERENCE_ANOMALY_SERVICE_LOCK:
            if _DINO_REFERENCE_ANOMALY_SERVICE is None:
                _DINO_REFERENCE_ANOMALY_SERVICE = DINOReferenceAnomalyService.from_settings()
    return _DINO_REFERENCE_ANOMALY_SERVICE


def reset_dino_reference_anomaly_service() -> None:
    global _DINO_REFERENCE_ANOMALY_SERVICE
    with _DINO_REFERENCE_ANOMALY_SERVICE_LOCK:
        _DINO_REFERENCE_ANOMALY_SERVICE = None


class DINOReferenceSkip(RuntimeError):
    def __init__(self, *, status: str, message: str, metadata: Mapping[str, Any]):
        super().__init__(message)
        self.status = status
        self.message = message
        self.metadata = dict(metadata)


def cv2_perspective_transform(points: Any, homography: Any) -> Any:
    import cv2

    return cv2.perspectiveTransform(points, homography)


def _point_quadrant_coverage(points: Any, image_width: int, image_height: int) -> float:
    if len(points) == 0:
        return 0.0
    x_mid = image_width / 2
    y_mid = image_height / 2
    quadrants = set()
    for x, y in points:
        quadrants.add((int(x >= x_mid), int(y >= y_mid)))
    return len(quadrants) / 4.0


def _point_edge_coverage(points: Any, image_width: int, image_height: int) -> float:
    if len(points) == 0:
        return 0.0
    xs = [float(point[0]) for point in points]
    ys = [float(point[1]) for point in points]
    edges = 0
    if min(xs) <= image_width * 0.25:
        edges += 1
    if max(xs) >= image_width * 0.75:
        edges += 1
    if min(ys) <= image_height * 0.25:
        edges += 1
    if max(ys) >= image_height * 0.75:
        edges += 1
    return edges / 4.0


def _point_bbox_coverage(points: Any, image_width: int, image_height: int) -> float:
    if len(points) == 0 or image_width <= 0 or image_height <= 0:
        return 0.0
    xs = [float(point[0]) for point in points]
    ys = [float(point[1]) for point in points]
    return max(0.0, (max(xs) - min(xs)) * (max(ys) - min(ys))) / (image_width * image_height)
