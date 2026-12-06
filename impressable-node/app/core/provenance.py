"""
Provenance tracking for all harness outputs.

Every canonical harness output (FamilyResult, DecisionRecord, GradeReport,
WorkspaceReadModel) carries a ProvenanceHeader so consumers always know:

  - Which schema version produced the output shape
  - Which rubric and policy versions drove the grading decisions
  - Which model weights were active during inference
  - Which harness code commit was running
  - When this run executed

Version computation
-------------------
  schema_version   : Hardcoded semver constant — bump when output shapes change.
  rubric_version   : SHA-256 of family_gate_policies.yaml content.
  policy_version   : SHA-256 of AcceptanceConfig default-threshold values.
  harness_version  : ``git rev-parse HEAD`` (trimmed) or the contents of a
                     VERSION file; falls back to "unknown".
  model_refs       : Caller-supplied dict mapping model name → version string.
  pipeline_run_id  : UUID generated fresh per pipeline execution.
  created_at       : ISO-8601 UTC timestamp.

Usage
-----
    from app.core.provenance import build_provenance

    prov = build_provenance(
        model_refs={
            "yolo": "v6_yolov26m",
            "gemma": "gemma-3-27b-it",
            "qwen":  "qwen2.5-vl-32b-instruct",
        }
    )
    family_result.provenance = prov
    grade_report.provenance  = prov   # same header — same run
"""

from __future__ import annotations

import hashlib
import json
import logging
import subprocess
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Schema version — bump this manually when any canonical output shape changes.
# Format: MAJOR.MINOR.PATCH
#   MAJOR — breaking field removals or type changes
#   MINOR — new optional fields added
#   PATCH — doc / comment-only changes
# ---------------------------------------------------------------------------

SCHEMA_VERSION = "1.0.0"

# Locate config files relative to this module's directory tree
_APP_DIR = Path(__file__).parent.parent          # impressable-node/app/
_RUBRIC_PATH = _APP_DIR / "config" / "family_gate_policies.yaml"
_VERSION_FILE = _APP_DIR.parent / "VERSION"      # impressable-node/VERSION


# ---------------------------------------------------------------------------
# ProvenanceHeader
# ---------------------------------------------------------------------------

class ProvenanceHeader(BaseModel):
    """Lightweight provenance stamp attached to every canonical harness output.

    All fields are read-only after construction.  When comparing two outputs
    for policy equivalence, compare ``rubric_version`` and ``policy_version``
    only — ``pipeline_run_id`` and ``created_at`` will always differ.
    """

    schema_version: str = Field(
        description="Semver of the output shape. Bump when field layout changes."
    )
    rubric_version: str = Field(
        description="SHA-256 hex digest of family_gate_policies.yaml content."
    )
    policy_version: str = Field(
        description="SHA-256 hex digest of AcceptanceConfig default thresholds."
    )
    harness_version: str = Field(
        description="Git commit hash (or 'unknown') of the running harness code."
    )
    model_refs: Dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Model name → version for each model active during this run. "
            "Keys e.g. 'yolo', 'gemma', 'qwen', 'claude'."
        ),
    )
    pipeline_run_id: str = Field(
        description="UUID unique to this pipeline execution."
    )
    created_at: str = Field(
        description="ISO-8601 UTC timestamp of when this header was generated."
    )

    model_config = ConfigDict(
        frozen=True,                # headers are immutable after creation
        protected_namespaces=(),    # model_refs doesn't conflict with Pydantic internals
    )


# ---------------------------------------------------------------------------
# Provenance comparison
# ---------------------------------------------------------------------------

class ProvenanceChangeKind(str, Enum):
    """High-level classification for provenance drift between two outputs."""

    NONE = "none"
    RUNTIME_ONLY = "runtime_only"
    SCHEMA = "schema_change"
    RUBRIC = "rubric_change"
    POLICY = "policy_change"
    MODEL = "model_change"
    HARNESS = "harness_change"
    MIXED = "mixed_change"
    MISSING = "missing_provenance"


@dataclass(frozen=True)
class ProvenanceComparison:
    """Structured comparison result for two provenance headers."""

    kind: ProvenanceChangeKind
    changed_fields: tuple[str, ...]
    message: str

    @property
    def is_meaningful_change(self) -> bool:
        """True when drift reflects more than run-id / timestamp churn."""
        return self.kind not in (
            ProvenanceChangeKind.NONE,
            ProvenanceChangeKind.RUNTIME_ONLY,
        )


# ---------------------------------------------------------------------------
# ProvenanceDiff — fine-grained per-component diff
# ---------------------------------------------------------------------------

@dataclass
class ProvenanceDiff:
    """Detailed field-level diff between two ProvenanceHeaders.

    Provides per-component change flags and an ``is_unexplained`` flag
    for golden/replay tooling that needs to explain *why* an output changed.

    ``is_unexplained`` is True only when the caller passed
    ``output_differs=True`` to ``ProvenanceComparator.compare()`` and no
    meaningful provenance field differed — i.e. the output regressed for
    an unknown reason.
    """

    rubric_changed: bool
    policy_changed: bool
    model_changed: Dict[str, Tuple[str, str]]   # {name: (old_ver, new_ver)}
    harness_changed: bool
    schema_changed: bool
    is_unexplained: bool  # output differs but every provenance field matches

    @property
    def has_any_provenance_change(self) -> bool:
        """True when at least one meaningful provenance field changed."""
        return any([
            self.rubric_changed,
            self.policy_changed,
            bool(self.model_changed),
            self.harness_changed,
            self.schema_changed,
        ])

    @property
    def changed_components(self) -> List[str]:
        """Sorted list of component names that changed (for changelog recording)."""
        parts: List[str] = []
        if self.schema_changed:
            parts.append("schema_version")
        if self.rubric_changed:
            parts.append("rubric_version")
        if self.policy_changed:
            parts.append("policy_version")
        if self.harness_changed:
            parts.append("harness_version")
        if self.model_changed:
            parts.append("model_refs")
        return sorted(parts)

    def explain(
        self,
        old_prov: Optional[Mapping[str, Any]] = None,
        new_prov: Optional[Mapping[str, Any]] = None,
    ) -> str:
        """Return a human-readable explanation of the diff.

        When ``old_prov`` / ``new_prov`` are supplied the message includes
        actual before → after values (e.g. abbreviated SHA hashes).
        """
        if self.is_unexplained:
            return (
                "Golden output changed: NO provenance changes detected. "
                "This is unexplained drift — investigate."
            )

        if not self.has_any_provenance_change:
            return "Golden output changed: no meaningful provenance difference detected."

        def _abbrev(v: str, n: int = 8) -> str:
            return v[:n] + "…" if len(v) > n else v

        lines: List[str] = ["Golden output changed:"]

        if self.schema_changed:
            if old_prov and new_prov:
                old_v = old_prov.get("schema_version", "?")
                new_v = new_prov.get("schema_version", "?")
                lines.append(
                    f"  schema_version changed ({old_v!r} → {new_v!r}). "
                    "Run --update-golden to accept."
                )
            else:
                lines.append("  schema_version changed. Run --update-golden to accept.")

        if self.rubric_changed:
            if old_prov and new_prov:
                old_v = _abbrev(old_prov.get("rubric_version", "?"))
                new_v = _abbrev(new_prov.get("rubric_version", "?"))
                lines.append(
                    f"  rubric_version changed ({old_v} → {new_v}). "
                    "This is likely an intentional rubric update. "
                    "Run --update-golden to accept."
                )
            else:
                lines.append(
                    "  rubric_version changed. "
                    "This is likely an intentional rubric update. "
                    "Run --update-golden to accept."
                )

        if self.policy_changed:
            if old_prov and new_prov:
                old_v = _abbrev(old_prov.get("policy_version", "?"))
                new_v = _abbrev(new_prov.get("policy_version", "?"))
                lines.append(
                    f"  policy_version changed ({old_v} → {new_v}). "
                    "This is likely an intentional policy update. "
                    "Run --update-golden to accept."
                )
            else:
                lines.append(
                    "  policy_version changed. "
                    "This is likely an intentional policy update. "
                    "Run --update-golden to accept."
                )

        if self.harness_changed:
            if old_prov and new_prov:
                old_v = old_prov.get("harness_version", "?")
                new_v = new_prov.get("harness_version", "?")
                lines.append(
                    f"  harness_version changed ({old_v!r} → {new_v!r}). "
                    "Run --update-golden if this is an intentional code change."
                )
            else:
                lines.append(
                    "  harness_version changed. "
                    "Run --update-golden if this is an intentional code change."
                )

        for name, (old_v, new_v) in sorted(self.model_changed.items()):
            lines.append(
                f"  model '{name}' changed ({old_v!r} → {new_v!r}). "
                "Run --update-golden if this is an intentional model update."
            )

        return "\n".join(lines)


# ---------------------------------------------------------------------------
# ProvenanceComparator
# ---------------------------------------------------------------------------

class ProvenanceComparator:
    """Compare two ProvenanceHeaders and produce a fine-grained ProvenanceDiff.

    Unlike the module-level ``compare_provenance()`` function which returns a
    coarse ``ProvenanceComparison``, this class returns a ``ProvenanceDiff``
    with per-component flags and model-level change details.

    Usage::

        cmp = ProvenanceComparator()
        diff = cmp.compare(golden_prov, actual_prov, output_differs=bool(diffs))
        print(diff.explain(golden_prov, actual_prov))
    """

    def compare(
        self,
        old: Optional[Mapping[str, Any]],
        new: Optional[Mapping[str, Any]],
        output_differs: bool = False,
    ) -> ProvenanceDiff:
        """Compare two provenance dicts (or ``None``) and return a ``ProvenanceDiff``.

        Args:
            old: The golden/expected provenance mapping (or ``None``).
            new: The actual/current provenance mapping (or ``None``).
            output_differs: Pass ``True`` when the non-provenance output also
                changed.  Enables ``is_unexplained`` detection: if the output
                changed but no provenance field differs, something drifted for
                an unknown reason.

        Returns:
            ``ProvenanceDiff`` with per-component change flags.
        """
        left = self._to_dict(old)
        right = self._to_dict(new)

        rubric_changed = left.get("rubric_version") != right.get("rubric_version")
        policy_changed = left.get("policy_version") != right.get("policy_version")
        harness_changed = left.get("harness_version") != right.get("harness_version")
        schema_changed = left.get("schema_version") != right.get("schema_version")

        old_models: Dict[str, str] = left.get("model_refs") or {}
        new_models: Dict[str, str] = right.get("model_refs") or {}
        all_keys = set(old_models) | set(new_models)
        model_changed: Dict[str, Tuple[str, str]] = {
            k: (old_models.get(k, ""), new_models.get(k, ""))
            for k in all_keys
            if old_models.get(k) != new_models.get(k)
        }

        has_provenance_change = any([
            rubric_changed,
            policy_changed,
            harness_changed,
            schema_changed,
            bool(model_changed),
        ])

        is_unexplained = output_differs and not has_provenance_change

        return ProvenanceDiff(
            rubric_changed=rubric_changed,
            policy_changed=policy_changed,
            model_changed=model_changed,
            harness_changed=harness_changed,
            schema_changed=schema_changed,
            is_unexplained=is_unexplained,
        )

    @staticmethod
    def _to_dict(
        prov: Optional[Mapping[str, Any]],
    ) -> Dict[str, Any]:
        if prov is None:
            return {}
        if isinstance(prov, ProvenanceHeader):
            return prov.model_dump()
        return dict(prov)


# ---------------------------------------------------------------------------
# Version computation helpers
# ---------------------------------------------------------------------------

def compute_rubric_version(rubric_path: Optional[Path] = None) -> str:
    """Return SHA-256 hex digest of family_gate_policies.yaml.

    Falls back to a stable sentinel if the file cannot be read so that the
    pipeline never hard-fails due to a missing config path (e.g. in unit tests
    that run without the full config tree).
    """
    path = rubric_path or _RUBRIC_PATH
    try:
        content = path.read_bytes()
        return hashlib.sha256(content).hexdigest()
    except OSError as exc:
        logger.warning("Cannot read rubric file %s: %s", path, exc)
        return "unknown-rubric"


def compute_policy_version() -> str:
    """Return SHA-256 hex digest of AcceptanceConfig default threshold values.

    The digest is computed over a canonical JSON representation of the
    dataclass default values, sorted by field name for stability.
    """
    try:
        from app.services.trust_engine import AcceptanceConfig  # noqa: PLC0415

        cfg = AcceptanceConfig()
        # Collect all numeric/bool fields from the dataclass
        import dataclasses as _dc
        threshold_dict = {
            f.name: getattr(cfg, f.name)
            for f in _dc.fields(cfg)
        }
        canonical = json.dumps(threshold_dict, sort_keys=True)
        return hashlib.sha256(canonical.encode()).hexdigest()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Cannot compute policy_version: %s", exc)
        return "unknown-policy"


def get_harness_version() -> str:
    """Return the git commit hash of HEAD, or the contents of VERSION file.

    Falls back to "unknown" so the pipeline never hard-fails when git is
    unavailable (e.g. Docker images without .git).
    """
    # 1. Try VERSION file first (cheapest, works in Docker)
    try:
        return _VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        pass

    # 2. Try git rev-parse
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short=12", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:  # noqa: BLE001
        pass

    return "unknown"


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def build_provenance(
    model_refs: Optional[Dict[str, str]] = None,
    run_id: Optional[str] = None,
    rubric_path: Optional[Path] = None,
) -> ProvenanceHeader:
    """Build a ProvenanceHeader for a new pipeline execution.

    Args:
        model_refs:  Dict mapping model name to version string.  Pass the
                     models actually used in this run, e.g.
                     ``{"yolo": "v6_yolov26m", "qwen": "qwen2.5-vl-32b-instruct"}``.
        run_id:      Optional explicit UUID string.  If omitted a fresh UUID4
                     is generated.
        rubric_path: Override path to family_gate_policies.yaml (for tests).

    Returns:
        Frozen ProvenanceHeader.
    """
    return ProvenanceHeader(
        schema_version=SCHEMA_VERSION,
        rubric_version=compute_rubric_version(rubric_path),
        policy_version=compute_policy_version(),
        harness_version=get_harness_version(),
        model_refs=dict(model_refs or {}),
        pipeline_run_id=run_id or str(uuid.uuid4()),
        created_at=datetime.now(timezone.utc).isoformat(),
    )


def compare_provenance(
    expected: Optional[Mapping[str, Any] | ProvenanceHeader],
    actual: Optional[Mapping[str, Any] | ProvenanceHeader],
) -> ProvenanceComparison:
    """Classify the provenance drift between two outputs.

    The comparison is intentionally coarse-grained so replay and golden tests
    can distinguish intentional rubric/policy/model shifts from runtime-only
    churn such as a fresh UUID or timestamp.
    """
    if expected is None and actual is None:
        return ProvenanceComparison(
            kind=ProvenanceChangeKind.NONE,
            changed_fields=(),
            message="No provenance present on either side.",
        )

    if expected is None or actual is None:
        return ProvenanceComparison(
            kind=ProvenanceChangeKind.MISSING,
            changed_fields=("provenance",),
            message="Provenance missing on one side of the comparison.",
        )

    if isinstance(expected, ProvenanceHeader):
        left = expected.model_dump()
    else:
        left = dict(expected)

    if isinstance(actual, ProvenanceHeader):
        right = actual.model_dump()
    else:
        right = dict(actual)

    changed_fields = tuple(
        field_name
        for field_name in (
            "schema_version",
            "rubric_version",
            "policy_version",
            "harness_version",
            "model_refs",
            "pipeline_run_id",
            "created_at",
        )
        if left.get(field_name) != right.get(field_name)
    )

    if not changed_fields:
        return ProvenanceComparison(
            kind=ProvenanceChangeKind.NONE,
            changed_fields=(),
            message="Provenance matches exactly.",
        )

    runtime_only_fields = {"pipeline_run_id", "created_at"}
    if set(changed_fields).issubset(runtime_only_fields):
        return ProvenanceComparison(
            kind=ProvenanceChangeKind.RUNTIME_ONLY,
            changed_fields=changed_fields,
            message="Only runtime-specific provenance fields changed.",
        )

    field_to_kind = {
        "schema_version": ProvenanceChangeKind.SCHEMA,
        "rubric_version": ProvenanceChangeKind.RUBRIC,
        "policy_version": ProvenanceChangeKind.POLICY,
        "model_refs": ProvenanceChangeKind.MODEL,
        "harness_version": ProvenanceChangeKind.HARNESS,
    }
    meaningful_kinds = {
        field_to_kind[name]
        for name in changed_fields
        if name in field_to_kind
    }

    if len(meaningful_kinds) == 1:
        kind = meaningful_kinds.pop()
    else:
        kind = ProvenanceChangeKind.MIXED

    changed = ", ".join(changed_fields)
    return ProvenanceComparison(
        kind=kind,
        changed_fields=changed_fields,
        message=f"Provenance drift detected: {changed}.",
    )
