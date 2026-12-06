"""Model registry — single source of truth for trained-model artifacts.

Phase 0.5.2. Replaces the auto-discovery in `config.py:_find_specialist_model`
which silently globbed `models/specialists/{class_name}_v*_best.pt` (YOLO
`.pt` only — invisible to RF-DETR checkpoints under `runs/specialists_v*/`).

The registry decouples promotion from filesystem state:
  - Every trained model has an entry with explicit (id, task, class, backend,
    artifact_path, status).
  - Promotion is a JSON edit to `data/model_registry.json`, reviewable as a
    diff in a PR.
  - Multiple models per class can coexist (one `status=production`, others
    `status=candidate`); the loader's `get_production` returns the production
    pick for runtime.
  - Backend is explicit (`yolo` | `rfdetr` | `m2f`), so a per-class swap from
    YOLO to RF-DETR is a JSON edit (assuming the runner supports the backend).

Consumed by:
  - `premium_pipeline.py::_run_specialist_proposals` for runtime specialist
    loading (replaces the `_s.{CLASS}_SPECIALIST_PATH` env-var auto-discovery).
  - `scripts/evals/*` (future) for cross-version comparison.
  - The v7 specialist refiner module (Phase 3) for routing proposals to the
    right backend.

Environment-variable overrides for individual classes (`CORNER_WEAR_SPECIALIST_PATH`
etc.) remain a debug escape hatch — set the env var to force a specific
artifact path, bypassing the registry.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_REGISTRY_PATH = _REPO_ROOT / "data" / "model_registry.json"


class ModelStatus(str, Enum):
    """Lifecycle status of a model entry."""

    PRODUCTION = "production"     # Currently served at inference
    CANDIDATE = "candidate"       # Trained but not promoted; eligible for A/B
    RETIRED = "retired"           # Previously served, kept for reproducibility
    LOCALIZATION_ASSIST = "localization_assist"  # Kept for optional localization/cropping; not served for inference


class Backend(str, Enum):
    """Inference backend a model uses. Dispatch key for specialist_runner."""

    YOLO = "yolo"        # YOLO `.pt` via SAHIDetector
    RFDETR = "rfdetr"    # RF-DETR `.pth` via rfdetr inference path
    M2F = "m2f"          # Mask2Former for Stage 2 bouncer

    @classmethod
    def from_str(cls, value: str) -> "Backend":
        return cls(value.lower())


@dataclass(frozen=True)
class ModelEntry:
    """One row in the model registry."""

    id: str                                 # Stable identifier, e.g. "corner_wear_v5_rfdetr"
    task: str                                # "specialist" | "stage1_detector" | "stage2_refiner"
    class_name: Optional[str]                # Defect class for specialists; None for multi-class
    backend: Backend
    artifact_path: str                       # Relative to repo root
    status: ModelStatus
    metrics: Dict[str, Any] = field(default_factory=dict)
    notes: Optional[str] = None
    trained_at: Optional[str] = None         # ISO-8601 timestamp
    git_sha: Optional[str] = None
    # Optional environment-variable override. When this entry is loaded for
    # inference, if the named env var is set to a non-empty path, that path
    # is used instead of `artifact_path`. Preserves the legacy debug escape
    # hatch (CORNER_WEAR_SPECIALIST_PATH=/some/path/) without hardcoding a
    # binding table in consumers.
    env_override_var: Optional[str] = None

    @property
    def absolute_artifact_path(self) -> Path:
        """Absolute path to the artifact, may or may not exist on this machine."""
        p = Path(self.artifact_path)
        if p.is_absolute():
            return p
        return _REPO_ROOT / p

    def exists_locally(self) -> bool:
        """True if the artifact file exists on this machine. Production
        deployments may have artifacts that dev machines don't (e.g. v4 YOLO
        specialists living in the deploy env)."""
        return self.absolute_artifact_path.exists()

    def resolved_artifact_path(self) -> str:
        """The path to actually load — honors env_override_var if set.

        Order of precedence:
          1. env_override_var (when set in env to a non-empty value) — debug
             escape hatch matching the legacy behavior.
          2. artifact_path from the registry entry.
        Returns the candidate path; caller must still verify existence
        before loading.
        """
        if self.env_override_var:
            import os as _os
            override = _os.getenv(self.env_override_var, "").strip()
            if override:
                return override
        return self.artifact_path

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "id": self.id,
            "task": self.task,
            "class": self.class_name,
            "backend": self.backend.value,
            "artifact_path": self.artifact_path,
            "status": self.status.value,
            "metrics": dict(self.metrics),
        }
        if self.notes is not None:
            out["notes"] = self.notes
        if self.trained_at is not None:
            out["trained_at"] = self.trained_at
        if self.git_sha is not None:
            out["git_sha"] = self.git_sha
        if self.env_override_var is not None:
            out["env_override_var"] = self.env_override_var
        return out

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ModelEntry":
        return cls(
            id=d["id"],
            task=d["task"],
            class_name=d.get("class"),
            backend=Backend.from_str(d["backend"]),
            artifact_path=d["artifact_path"],
            status=ModelStatus(d["status"]),
            metrics=dict(d.get("metrics", {})),
            notes=d.get("notes"),
            trained_at=d.get("trained_at"),
            git_sha=d.get("git_sha"),
            env_override_var=d.get("env_override_var"),
        )


@dataclass(frozen=True)
class Registry:
    """In-memory view of the model registry JSON."""

    schema_version: int
    models: List[ModelEntry]

    # ---------------------------------------------------------- load / save
    @classmethod
    def load(cls, path: Optional[Path] = None) -> "Registry":
        """Load the registry from disk. Defaults to `data/model_registry.json`
        at the repo root."""
        registry_path = Path(path) if path else _DEFAULT_REGISTRY_PATH
        if not registry_path.exists():
            return cls(schema_version=1, models=[])
        data = json.loads(registry_path.read_text(encoding="utf-8"))
        return cls(
            schema_version=data.get("schema_version", 1),
            models=[ModelEntry.from_dict(m) for m in data.get("models", [])],
        )

    def save(self, path: Optional[Path] = None) -> None:
        """Write back to disk. Used by promotion tooling, not by runtime."""
        registry_path = Path(path) if path else _DEFAULT_REGISTRY_PATH
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        out = {
            "schema_version": self.schema_version,
            "models": [m.to_dict() for m in self.models],
        }
        registry_path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")

    # ---------------------------------------------------------- lookups
    def get_production(self, task: str, class_name: Optional[str]) -> List[ModelEntry]:
        """Return all `status=production` entries for this (task, class).

        Returns a list because production legitimately has multiple specialists
        per class today: e.g., `spine_tick_v4` and `spine_stress_v1` both run
        and have their proposals appended (see `premium_pipeline.py:2298-2299`).
        Callers that expect exactly one production pick should use
        `get_production_one` and handle the `RegistryConflict` it raises.
        """
        return [
            m for m in self.models
            if m.task == task
            and m.class_name == class_name
            and m.status == ModelStatus.PRODUCTION
        ]

    def get_production_one(
        self, task: str, class_name: Optional[str]
    ) -> Optional[ModelEntry]:
        """Return exactly one production entry for this (task, class) — or
        None if there are zero. Raises `RegistryConflict` if there is more
        than one, for slots where multiplicity is invalid (most slots).
        """
        matches = self.get_production(task, class_name)
        if len(matches) > 1:
            raise RegistryConflict(
                f"Expected exactly one production entry for task={task} "
                f"class={class_name}, got {len(matches)}: {[m.id for m in matches]}"
            )
        return matches[0] if matches else None

    def get_candidates(self, task: str, class_name: Optional[str]) -> List[ModelEntry]:
        """Return all `status=candidate` entries for this (task, class).
        Useful for A/B selection in Phase 3 / Phase 4 of v7."""
        return [
            m for m in self.models
            if m.task == task
            and m.class_name == class_name
            and m.status == ModelStatus.CANDIDATE
        ]

    def find_by_id(self, model_id: str) -> Optional[ModelEntry]:
        for m in self.models:
            if m.id == model_id:
                return m
        return None

    def all_for_class(self, class_name: str) -> List[ModelEntry]:
        """Every entry (production, candidate, retired) for a given class."""
        return [m for m in self.models if m.class_name == class_name]


class RegistryConflict(RuntimeError):
    """Raised when the registry has structurally inconsistent entries
    (e.g., two production picks for the same slot)."""


# ---------------------------------------------------------- cached accessor
@lru_cache(maxsize=1)
def _cached_load() -> Registry:
    return Registry.load()


def get_registry() -> Registry:
    """Cached singleton accessor. Tests can call
    `_cached_load.cache_clear()` to force a reload."""
    return _cached_load()


def reload_registry() -> Registry:
    """Force-reload the cached registry. Call after a registry edit."""
    _cached_load.cache_clear()
    return _cached_load()
