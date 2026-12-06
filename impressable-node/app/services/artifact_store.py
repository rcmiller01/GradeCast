"""
Artifact Store — persistence layer for pipeline stage outputs and binary blobs.

The ArtifactStore ABC unifies two storage concerns:

  1. Binary blobs  — crop images, resized view images, mask PNGs
  2. Stage records — typed JSON records (ScoutRecord, DetectorRecord, …)
                     that form the immutable evidence chain.

The default implementation is LocalFsArtifactStore which writes to a local
directory tree.  Drop-in S3/Redis implementations can replace it by
subclassing ArtifactStore without changing any pipeline code.

Directory layout for LocalFsArtifactStore
------------------------------------------
{base_dir}/
  blobs/
    {artifact_id}            ← raw bytes (JPEG, PNG, …)
    {artifact_id}.meta.json  ← {"content_type": "...", "size_bytes": N}
  records/
    {job_id}/
      scout/
        {record_id}.json
      detector/
        {record_id}.json
      challenger/
        {record_id}.json
      severity/
        {record_id}.json
      family_result/
        {record_id}.json
      decision/
        {record_id}.json

Replay contract
---------------
Given only a job_id you can reconstruct the full decision chain:

    store = get_artifact_store()
    scouts   = store.list_typed_records(ScoutRecord,   job_id)
    detectors= store.list_typed_records(DetectorRecord, job_id)
    families = store.list_typed_records(FamilyResult,   job_id)
    decision = store.list_typed_records(DecisionRecord, job_id)[0]

    # Fetch the crop for a specific defect
    crop_bytes = store.get_blob(families[0].crop_artifact_id)

Training export contract
------------------------
    for fr in store.list_typed_records(FamilyResult, job_id):
        if not fr.accepted or fr.is_duplicate:
            continue
        crop = Image.open(io.BytesIO(store.get_blob(fr.crop_artifact_id)))
        label = {"class": fr.defect_type, "bbox": fr.bbox, "severity": fr.final_severity}
        # … write to COCO / YOLO dataset
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional, Type, TypeVar

from app.models.pipeline_records import ArtifactRef, StageRecord

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=StageRecord)


# ---------------------------------------------------------------------------
# Abstract interface
# ---------------------------------------------------------------------------


class ArtifactStore(ABC):
    """Persistence layer for pipeline artifacts and stage records.

    Implementations must be thread-safe for concurrent writes from
    async pipeline stages.
    """

    # ── Binary blobs ────────────────────────────────────────────────────────

    @abstractmethod
    def put_blob(
        self,
        data: bytes,
        artifact_id: Optional[str] = None,
        content_type: str = "image/jpeg",
    ) -> ArtifactRef:
        """Persist a binary artifact and return an ArtifactRef.

        If artifact_id is None a new UUID is generated.
        The call is idempotent: writing the same artifact_id twice
        overwrites the previous value.
        """

    @abstractmethod
    def get_blob(self, artifact_id: str) -> bytes:
        """Retrieve raw bytes for an artifact.

        Raises KeyError if the artifact is not found.
        """

    def blob_exists(self, artifact_id: str) -> bool:
        """Return True if the artifact exists.  Default: try get_blob."""
        try:
            self.get_blob(artifact_id)
            return True
        except KeyError:
            return False

    # ── Stage records ───────────────────────────────────────────────────────

    @abstractmethod
    def put_record(self, record: StageRecord) -> None:
        """Persist a typed stage record immediately.

        Records are immutable once written; this method is idempotent
        (writing the same record.id again is safe).
        """

    @abstractmethod
    def get_record(
        self,
        record_type: str,
        record_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Retrieve a record as a raw dict.

        Returns None if not found.  record_type is used for routing
        (avoids a global scan in filesystem-backed stores).
        """

    @abstractmethod
    def list_records(
        self,
        record_type: str,
        job_id: str,
    ) -> List[Dict[str, Any]]:
        """Return all records of the given type for a job, sorted by created_at."""

    # ── Typed convenience helpers ────────────────────────────────────────────

    def get_typed_record(
        self,
        model_cls: Type[T],
        record_id: str,
    ) -> Optional[T]:
        """Retrieve and deserialize a record as a specific StageRecord subtype."""
        record_type = model_cls.model_fields["record_type"].default
        raw = self.get_record(record_type, record_id)
        if raw is None:
            return None
        return model_cls.model_validate(raw)

    def list_typed_records(
        self,
        model_cls: Type[T],
        job_id: str,
    ) -> List[T]:
        """List and deserialize all records of the given type for a job."""
        record_type = model_cls.model_fields["record_type"].default
        raw_list = self.list_records(record_type, job_id)
        result = []
        for raw in raw_list:
            try:
                result.append(model_cls.model_validate(raw))
            except Exception as exc:
                logger.warning(
                    "Failed to deserialize %s record %s: %s",
                    record_type, raw.get("id", "?"), exc,
                )
        return result

    # ── Bulk replay helpers ──────────────────────────────────────────────────

    def reconstruct_chain(self, job_id: str) -> Dict[str, List[Dict[str, Any]]]:
        """Load all stage records for a job, keyed by record_type.

        Returns a dict like:
            {
                "scout":         [...],
                "detector":      [...],
                "challenger":    [...],
                "severity":      [...],
                "family_result": [...],
                "decision":      [...],
            }
        """
        from app.models.pipeline_records import (
            ScoutRecord, DetectorRecord, ChallengerRecord,
            SeverityRecord, FamilyResult, DecisionRecord,
        )
        return {
            "scout":         self.list_records("scout", job_id),
            "detector":      self.list_records("detector", job_id),
            "challenger":    self.list_records("challenger", job_id),
            "severity":      self.list_records("severity", job_id),
            "family_result": self.list_records("family_result", job_id),
            "decision":      self.list_records("decision", job_id),
        }


# ---------------------------------------------------------------------------
# Local filesystem implementation
# ---------------------------------------------------------------------------


class LocalFsArtifactStore(ArtifactStore):
    """Filesystem-backed ArtifactStore.

    Suitable for local development, EC2 runs writing to EBS, and testing.
    For production S3-backed storage, subclass ArtifactStore instead.
    """

    def __init__(self, base_dir: str):
        self.base_dir = Path(base_dir)
        (self.base_dir / "blobs").mkdir(parents=True, exist_ok=True)
        (self.base_dir / "records").mkdir(parents=True, exist_ok=True)
        logger.debug("LocalFsArtifactStore initialised at %s", self.base_dir)

    # ── Binary blobs ─────────────────────────────────────────────────────────

    def put_blob(
        self,
        data: bytes,
        artifact_id: Optional[str] = None,
        content_type: str = "image/jpeg",
    ) -> ArtifactRef:
        if artifact_id is None:
            artifact_id = uuid.uuid4().hex

        blob_path = self.base_dir / "blobs" / artifact_id
        blob_path.write_bytes(data)

        meta_path = self.base_dir / "blobs" / f"{artifact_id}.meta.json"
        meta_path.write_text(
            json.dumps({"content_type": content_type, "size_bytes": len(data)})
        )

        uri = str(blob_path.relative_to(self.base_dir))
        return ArtifactRef(
            artifact_id=artifact_id,
            content_type=content_type,
            uri=uri,
            size_bytes=len(data),
        )

    def get_blob(self, artifact_id: str) -> bytes:
        blob_path = self.base_dir / "blobs" / artifact_id
        if not blob_path.exists():
            raise KeyError(f"Artifact not found: {artifact_id!r}")
        return blob_path.read_bytes()

    def blob_exists(self, artifact_id: str) -> bool:
        return (self.base_dir / "blobs" / artifact_id).exists()

    # ── Stage records ─────────────────────────────────────────────────────────

    def _record_path(
        self, record_type: str, job_id: str, record_id: str
    ) -> Path:
        d = self.base_dir / "records" / job_id / record_type
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{record_id}.json"

    def _record_dir(self, record_type: str, job_id: str) -> Path:
        return self.base_dir / "records" / job_id / record_type

    def put_record(self, record: StageRecord) -> None:
        path = self._record_path(record.record_type, record.job_id, record.id)
        path.write_text(record.model_dump_json())

    def get_record(
        self,
        record_type: str,
        record_id: str,
    ) -> Optional[Dict[str, Any]]:
        # Fast path: scan job dirs for the matching record.
        # This is O(jobs) but jobs are small and this is called infrequently.
        records_root = self.base_dir / "records"
        if not records_root.exists():
            return None
        for job_dir in records_root.iterdir():
            if not job_dir.is_dir():
                continue
            path = job_dir / record_type / f"{record_id}.json"
            if path.exists():
                try:
                    return json.loads(path.read_text())
                except (json.JSONDecodeError, OSError) as exc:
                    logger.warning("Failed to read record %s: %s", path, exc)
                    return None
        return None

    def list_records(
        self,
        record_type: str,
        job_id: str,
    ) -> List[Dict[str, Any]]:
        record_dir = self._record_dir(record_type, job_id)
        if not record_dir.exists():
            return []
        records = []
        for path in record_dir.glob("*.json"):
            try:
                records.append(json.loads(path.read_text()))
            except (json.JSONDecodeError, OSError) as exc:
                logger.warning("Failed to read record file %s: %s", path, exc)
        records.sort(key=lambda r: r.get("created_at", ""))
        return records


# ---------------------------------------------------------------------------
# S3/RustFS implementation
# ---------------------------------------------------------------------------


class S3ArtifactStore(ArtifactStore):
    """S3-compatible ArtifactStore for RustFS or AWS S3."""

    def __init__(self, bucket: str, prefix: str = "artifact-store"):
        from app.services import s3_client

        normalized_bucket = s3_client.normalize_bucket_name(bucket)
        if not normalized_bucket:
            raise ValueError("S3ArtifactStore requires a bucket name")

        self.bucket = normalized_bucket
        self.prefix = prefix.strip("/")
        self._s3 = s3_client._get_s3_client()
        if not self._s3:
            raise RuntimeError("S3ArtifactStore could not initialize an S3 client")
        logger.debug(
            "S3ArtifactStore initialised at s3://%s/%s",
            self.bucket,
            self.prefix or "",
        )

    def _key(self, *parts: str) -> str:
        clean_parts = [p.strip("/") for p in parts if p]
        if self.prefix:
            clean_parts.insert(0, self.prefix)
        return "/".join(clean_parts)

    def _read_json(self, key: str) -> Optional[Dict[str, Any]]:
        try:
            resp = self._s3.get_object(Bucket=self.bucket, Key=key)
            return json.loads(resp["Body"].read())
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to read S3 artifact JSON %s: %s", key, exc)
            return None

    # ── Binary blobs ─────────────────────────────────────────────────────────

    def put_blob(
        self,
        data: bytes,
        artifact_id: Optional[str] = None,
        content_type: str = "image/jpeg",
    ) -> ArtifactRef:
        if artifact_id is None:
            artifact_id = uuid.uuid4().hex

        blob_key = self._key("blobs", artifact_id)
        meta_key = self._key("blobs", f"{artifact_id}.meta.json")
        self._s3.put_object(
            Bucket=self.bucket,
            Key=blob_key,
            Body=data,
            ContentType=content_type,
        )
        self._s3.put_object(
            Bucket=self.bucket,
            Key=meta_key,
            Body=json.dumps({"content_type": content_type, "size_bytes": len(data)}).encode(),
            ContentType="application/json",
        )
        return ArtifactRef(
            artifact_id=artifact_id,
            content_type=content_type,
            uri=f"s3://{self.bucket}/{blob_key}",
            size_bytes=len(data),
        )

    def get_blob(self, artifact_id: str) -> bytes:
        blob_key = self._key("blobs", artifact_id)
        try:
            resp = self._s3.get_object(Bucket=self.bucket, Key=blob_key)
            return resp["Body"].read()
        except Exception as exc:  # noqa: BLE001
            raise KeyError(f"Artifact not found: {artifact_id!r}") from exc

    def blob_exists(self, artifact_id: str) -> bool:
        blob_key = self._key("blobs", artifact_id)
        try:
            self._s3.head_object(Bucket=self.bucket, Key=blob_key)
            return True
        except Exception:  # noqa: BLE001
            return False

    # ── Stage records ─────────────────────────────────────────────────────────

    def _record_key(self, record_type: str, job_id: str, record_id: str) -> str:
        return self._key("records", job_id, record_type, f"{record_id}.json")

    def put_record(self, record: StageRecord) -> None:
        key = self._record_key(record.record_type, record.job_id, record.id)
        self._s3.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=record.model_dump_json().encode(),
            ContentType="application/json",
        )

    def get_record(
        self,
        record_type: str,
        record_id: str,
    ) -> Optional[Dict[str, Any]]:
        suffix = f"/{record_type}/{record_id}.json"
        paginator = self._s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=self._key("records")):
            for obj in page.get("Contents", []):
                key = obj.get("Key", "")
                if key.endswith(suffix):
                    return self._read_json(key)
        return None

    def list_records(
        self,
        record_type: str,
        job_id: str,
    ) -> List[Dict[str, Any]]:
        prefix = self._key("records", job_id, record_type)
        paginator = self._s3.get_paginator("list_objects_v2")
        records: List[Dict[str, Any]] = []
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                key = obj.get("Key", "")
                if not key.endswith(".json"):
                    continue
                record = self._read_json(key)
                if record is not None:
                    records.append(record)
        records.sort(key=lambda r: r.get("created_at", ""))
        return records


# ---------------------------------------------------------------------------
# Singleton factory
# ---------------------------------------------------------------------------

_store_instance: Optional[ArtifactStore] = None
_store_lock_import = False  # lightweight flag to avoid reentrant init


def get_artifact_store(base_dir: Optional[str] = None) -> ArtifactStore:
    """Return the process-global artifact store, creating it on first call.

    base_dir is read from the ARTIFACT_STORE_DIR env-var when not provided.
    Override base_dir to get an isolated store in tests.
    """
    global _store_instance
    if _store_instance is not None:
        return _store_instance

    if base_dir is None and os.getenv("ARTIFACT_STORE_BACKEND", "local").lower() == "s3":
        bucket = os.getenv("ARTIFACT_S3_BUCKET") or os.getenv("S3_BUCKET")
        prefix = os.getenv("ARTIFACT_S3_PREFIX", "artifact-store")
        if bucket:
            _store_instance = S3ArtifactStore(bucket=bucket, prefix=prefix)
            logger.info("ArtifactStore initialised: s3://%s/%s", bucket, prefix)
            return _store_instance
        logger.warning("ARTIFACT_STORE_BACKEND=s3 but no artifact bucket is configured")

    if base_dir is None:
        base_dir = os.getenv(
            "ARTIFACT_STORE_DIR",
            str(
                Path(__file__).resolve().parents[2]
                / "data"
                / "artifact_store"
            ),
        )

    _store_instance = LocalFsArtifactStore(base_dir)
    logger.info("ArtifactStore initialised: %s", base_dir)
    return _store_instance


def set_artifact_store(store: ArtifactStore) -> None:
    """Override the global store — intended for testing."""
    global _store_instance
    _store_instance = store
