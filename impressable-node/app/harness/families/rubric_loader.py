"""
harness.families.rubric_loader
===============================

Loader contract and default implementation for family rubric configuration files.

Rubric files live in the ``rubrics/`` subdirectory alongside this module.
Family lane code uses ``RubricLoader`` to retrieve rubric guidance without
ad-hoc filesystem access.

File naming and versioning convention
--------------------------------------
Rubric files follow the pattern::

    <family_bucket>_v<major_version>.yaml

Examples:
    spine_defects_v1.yaml
    corner_edge_wear_v1.yaml
    crease_fold_defects_v1.yaml
    stain_discoloration_v1.yaml

Fields inside each YAML file:
    - ``family_bucket`` (str): canonical FamilyBucket value
    - ``version`` (str): explicit version string (e.g. ``"1.0"``)
    - ``family_ruleset_version`` (str): version passed into FamilyScope
    - ``description`` (str): short human-readable description
    - ``included_defect_themes`` (list[str])
    - ``excluded_defect_themes`` (list[str])
    - ``spatial_prior`` (dict): strong/weak location cues
    - ``impostor_patterns`` (list[str])
    - ``severity_guidance`` (dict): trace → severe
    - ``model_version_refs`` (dict): detector/challenger/severity versions

When a new version of a rubric is released, create a new file
(e.g., ``spine_defects_v2.yaml``) without deleting v1, so audit queries
can reference the exact rubric active when a decision was made.

Design rules
------------
- ``RubricLoader`` is a ``@runtime_checkable`` Protocol — callers depend on
  the interface; the filesystem implementation is one option.
- ``FileSystemRubricLoader`` is the default loader; tests may substitute
  any object satisfying the protocol.
- Rubric YAML files are cached in-memory on first load per (bucket, version).
- This module must NOT import from harness.runtime, harness.persistence,
  harness.review, or harness.reporting.
"""

from __future__ import annotations

import os
import re
from typing import Protocol, runtime_checkable

# PyYAML is an optional dependency; import guard allows the module to be
# imported in environments where yaml is not available (stubs still work).
try:
    import yaml as _yaml
    _YAML_AVAILABLE = True
except ImportError:
    _YAML_AVAILABLE = False

_RUBRICS_DIR = os.path.join(os.path.dirname(__file__), "rubrics")

# Regex: <family_bucket>_v<version>.yaml
_RUBRIC_FILE_RE = re.compile(r"^(?P<bucket>.+)_v(?P<version>[0-9]+(?:\.[0-9]+)*)\.yaml$")


# ---------------------------------------------------------------------------
# RubricLoader Protocol
# ---------------------------------------------------------------------------

@runtime_checkable
class RubricLoader(Protocol):
    """Contract for loading family rubric configuration.

    Implementations may read from the filesystem, a database, an object store,
    or an in-memory stub for tests.
    """

    def load_rubric(self, family_bucket: str, version: str | None = None) -> dict:
        """Return the rubric dict for *family_bucket*.

        Parameters
        ----------
        family_bucket:
            The FamilyBucket value (e.g. ``"spine_defects"``).
        version:
            If provided, load the exact version; otherwise load the latest
            available version for the bucket.

        Returns
        -------
        dict
            Parsed rubric payload.

        Raises
        ------
        KeyError
            If no rubric exists for the given bucket (and version).
        """
        ...

    def list_available_rubrics(self) -> list[str]:
        """Return a list of available family bucket names (deduplicated).

        Returns
        -------
        list[str]
            Sorted list of family bucket names that have at least one rubric.
        """
        ...

    def get_current_rubric_version(self, family_bucket: str) -> str:
        """Return the highest available version string for *family_bucket*.

        Parameters
        ----------
        family_bucket:
            The FamilyBucket value.

        Returns
        -------
        str
            Version string (e.g. ``"1.0"``).

        Raises
        ------
        KeyError
            If no rubric exists for the bucket.
        """
        ...


# ---------------------------------------------------------------------------
# FileSystemRubricLoader — default implementation
# ---------------------------------------------------------------------------

class FileSystemRubricLoader:
    """Loads family rubric YAML files from the ``rubrics/`` directory.

    Parameters
    ----------
    rubrics_dir:
        Path to the directory containing rubric YAML files.
        Defaults to the ``rubrics/`` directory co-located with this module.
    """

    def __init__(self, rubrics_dir: str | None = None) -> None:
        self._rubrics_dir = rubrics_dir or _RUBRICS_DIR
        self._cache: dict[tuple[str, str], dict] = {}

    # ------------------------------------------------------------------ #
    # Public interface                                                     #
    # ------------------------------------------------------------------ #

    def load_rubric(self, family_bucket: str, version: str | None = None) -> dict:
        if version is None:
            version = self.get_current_rubric_version(family_bucket)
        cache_key = (family_bucket, version)
        if cache_key not in self._cache:
            self._cache[cache_key] = self._read_yaml(family_bucket, version)
        return self._cache[cache_key]

    def list_available_rubrics(self) -> list[str]:
        buckets: set[str] = set()
        for filename in self._iter_rubric_files():
            m = _RUBRIC_FILE_RE.match(filename)
            if m:
                buckets.add(m.group("bucket"))
        return sorted(buckets)

    def get_current_rubric_version(self, family_bucket: str) -> str:
        versions = self._get_versions_for_bucket(family_bucket)
        if not versions:
            raise KeyError(
                f"No rubric files found for family_bucket={family_bucket!r} "
                f"in {self._rubrics_dir}"
            )
        return max(versions, key=_version_tuple)

    # ------------------------------------------------------------------ #
    # Private helpers                                                      #
    # ------------------------------------------------------------------ #

    def _iter_rubric_files(self) -> list[str]:
        try:
            return os.listdir(self._rubrics_dir)
        except FileNotFoundError:
            return []

    def _get_versions_for_bucket(self, family_bucket: str) -> list[str]:
        versions: list[str] = []
        for filename in self._iter_rubric_files():
            m = _RUBRIC_FILE_RE.match(filename)
            if m and m.group("bucket") == family_bucket:
                versions.append(m.group("version"))
        return versions

    def _read_yaml(self, family_bucket: str, version: str) -> dict:
        filename = f"{family_bucket}_v{version}.yaml"
        path = os.path.join(self._rubrics_dir, filename)
        if not os.path.isfile(path):
            raise KeyError(f"Rubric file not found: {path}")
        if not _YAML_AVAILABLE:
            raise ImportError(
                "PyYAML is required to load rubric files. "
                "Install it with: pip install pyyaml"
            )
        with open(path, encoding="utf-8") as f:
            data = _yaml.safe_load(f)
        return data if data is not None else {}


# ---------------------------------------------------------------------------
# InMemoryRubricLoader — for tests
# ---------------------------------------------------------------------------

class InMemoryRubricLoader:
    """In-memory rubric stub for unit tests.

    Usage::

        loader = InMemoryRubricLoader(rubrics={
            ("spine_defects", "1.0"): {"family_bucket": "spine_defects", ...},
        })
    """

    def __init__(self, rubrics: dict[tuple[str, str], dict] | None = None) -> None:
        self._rubrics: dict[tuple[str, str], dict] = rubrics or {}

    def load_rubric(self, family_bucket: str, version: str | None = None) -> dict:
        if version is None:
            version = self.get_current_rubric_version(family_bucket)
        key = (family_bucket, version)
        if key not in self._rubrics:
            raise KeyError(f"No rubric for {family_bucket!r} v{version!r} in stub")
        return self._rubrics[key]

    def list_available_rubrics(self) -> list[str]:
        return sorted({bucket for bucket, _ in self._rubrics})

    def get_current_rubric_version(self, family_bucket: str) -> str:
        versions = [v for b, v in self._rubrics if b == family_bucket]
        if not versions:
            raise KeyError(f"No rubric for {family_bucket!r} in stub")
        return max(versions, key=_version_tuple)

    def register(self, family_bucket: str, version: str, payload: dict) -> None:
        """Register a rubric for testing."""
        self._rubrics[(family_bucket, version)] = payload


# ---------------------------------------------------------------------------
# Private utility
# ---------------------------------------------------------------------------

def _version_tuple(version: str) -> tuple[int, ...]:
    """Convert a version string like ``"1.0"`` into a sortable tuple."""
    try:
        return tuple(int(p) for p in version.split("."))
    except ValueError:
        return (0,)
