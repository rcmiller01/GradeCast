"""Canonical backend access to shared audit-family field requirements."""

from __future__ import annotations

import json
from pathlib import Path

_POLICY_PATH = Path(__file__).resolve().parents[3] / "config" / "audit_family_policy.json"
_POLICY = json.loads(_POLICY_PATH.read_text(encoding="utf-8"))
SEVERITY_OPTIONAL_AUDIT_FAMILIES = frozenset(
    str(family) for family in _POLICY.get("severity_optional_families") or []
)


def severity_required_for_audit_family(family: str) -> bool:
    return str(family or "").strip() not in SEVERITY_OPTIONAL_AUDIT_FAMILIES
