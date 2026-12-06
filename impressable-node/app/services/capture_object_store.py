"""Immutable object storage for byte-exact mobile capture originals."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol


@dataclass(frozen=True)
class StoredObject:
    key: str
    sha256: str
    byte_size: int
    content_type: str


class CaptureObjectStore(Protocol):
    def staging_file(self) -> tuple[BinaryIO, Path]: ...
    def put_immutable(
        self,
        staged_path: Path,
        key: str,
        sha256: str,
        byte_size: int,
        content_type: str,
    ) -> StoredObject: ...
    def read(self, key: str) -> bytes: ...
    def head(self, key: str) -> StoredObject | None: ...
    def exists(self, key: str) -> bool: ...
    def list_keys(self, prefix: str) -> list[str]: ...
    def delete(self, key: str) -> bool: ...


def _safe_key(key: str) -> str:
    normalized = key.strip("/")
    parts = normalized.split("/")
    if not normalized or any(part in {"", ".", ".."} for part in parts):
        raise ValueError("invalid capture object key")
    if any("\\" in part for part in parts):
        raise ValueError("invalid capture object key")
    return normalized


class LocalCaptureObjectStore:
    """Filesystem store with exclusive create and application hash checks."""

    def __init__(self, base_dir: str | Path):
        self.base_dir = Path(base_dir).resolve()
        self.objects_dir = self.base_dir / "objects"
        self.staging_dir = self.base_dir / "staging"
        self.objects_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)

    def staging_file(self) -> tuple[BinaryIO, Path]:
        descriptor, raw_path = tempfile.mkstemp(prefix="capture-", dir=self.staging_dir)
        path = Path(raw_path)
        return os.fdopen(descriptor, "w+b"), path

    def put_immutable(
        self,
        staged_path: Path,
        key: str,
        sha256: str,
        byte_size: int,
        content_type: str,
    ) -> StoredObject:
        key = _safe_key(key)
        target = (self.objects_dir / key).resolve()
        if self.objects_dir not in target.parents:
            raise ValueError("capture object escaped storage root")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with target.open("xb") as destination, staged_path.open("rb") as source:
                shutil.copyfileobj(source, destination, length=1024 * 1024)
                destination.flush()
                os.fsync(destination.fileno())
        except FileExistsError:
            existing = self.head(key)
            if existing and existing.sha256 == sha256 and existing.byte_size == byte_size:
                return existing
            raise FileExistsError("immutable capture object key already contains different bytes")

        stored = self.head(key)
        if stored is None or stored.sha256 != sha256 or stored.byte_size != byte_size:
            target.unlink(missing_ok=True)
            raise IOError("capture object verification failed")
        return StoredObject(key, sha256, byte_size, content_type)

    def read(self, key: str) -> bytes:
        target = self._path(key)
        if not target.is_file():
            raise KeyError(key)
        return target.read_bytes()

    def head(self, key: str) -> StoredObject | None:
        target = self._path(key)
        if not target.is_file():
            return None
        digest = hashlib.sha256()
        size = 0
        with target.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
                size += len(chunk)
        return StoredObject(key, digest.hexdigest(), size, "application/octet-stream")

    def exists(self, key: str) -> bool:
        """Whether the object is there; see ``S3CaptureObjectStore.exists``."""
        return self._path(key).is_file()

    def list_keys(self, prefix: str) -> list[str]:
        """Keys that start with ``prefix``; the last segment may be partial."""
        safe = _safe_key(prefix)
        parent, _, stem = safe.rpartition("/")
        directory = (self.objects_dir / parent).resolve() if parent else self.objects_dir
        if directory != self.objects_dir and self.objects_dir not in directory.parents:
            raise ValueError("capture object escaped storage root")
        if not directory.is_dir():
            return []
        return sorted(
            path.relative_to(self.objects_dir).as_posix()
            for path in directory.rglob("*")
            if path.is_file() and path.relative_to(self.objects_dir).as_posix().startswith(safe)
        )

    def delete(self, key: str) -> bool:
        """Remove one object. The archive is otherwise write-once: the only caller is the deletion
        of a whole account (``services/accounts.delete_account``). True if something was removed."""
        try:
            self._path(key).unlink()
            return True
        except FileNotFoundError:
            return False

    def _path(self, key: str) -> Path:
        target = (self.objects_dir / _safe_key(key)).resolve()
        if self.objects_dir not in target.parents:
            raise ValueError("capture object escaped storage root")
        return target


def _refusal(exc: Exception) -> tuple[int | None, str]:
    """The HTTP status and error code of an S3 client error; (None, "") for anything else."""
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return None, ""
    status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    return status, str((response.get("Error") or {}).get("Code") or "")


def _says_not_found(exc: Exception) -> bool:
    status, code = _refusal(exc)
    return status == 404 or code in {"404", "NoSuchKey", "NotFound"}


def _says_forbidden(exc: Exception) -> bool:
    status, code = _refusal(exc)
    return status == 403 or code in {"403", "AccessDenied", "Forbidden"}


class S3CaptureObjectStore:
    """RustFS/S3 implementation using conditional immutable writes."""

    def __init__(self, bucket: str, prefix: str = "capture-archive"):
        from app.services import s3_client

        self.bucket = s3_client.normalize_bucket_name(bucket)
        if not self.bucket:
            raise ValueError("capture bucket is required")
        self.prefix = prefix.strip("/")
        self.client = s3_client._get_s3_client()
        if self.client is None:
            raise RuntimeError("S3 capture store is unavailable")
        self.local_staging = Path(
            os.getenv("CAPTURE_STAGING_DIR", "/tmp/comic_grader_capture_staging")
        )
        self.local_staging.mkdir(parents=True, exist_ok=True)

    def staging_file(self) -> tuple[BinaryIO, Path]:
        descriptor, raw_path = tempfile.mkstemp(prefix="capture-", dir=self.local_staging)
        path = Path(raw_path)
        return os.fdopen(descriptor, "w+b"), path

    def put_immutable(
        self,
        staged_path: Path,
        key: str,
        sha256: str,
        byte_size: int,
        content_type: str,
    ) -> StoredObject:
        object_key = self._key(key)
        try:
            with staged_path.open("rb") as body:
                self.client.put_object(
                    Bucket=self.bucket,
                    Key=object_key,
                    Body=body,
                    ContentLength=byte_size,
                    ContentType=content_type,
                    Metadata={"sha256": sha256},
                    IfNoneMatch="*",
                )
        except Exception as exc:  # noqa: BLE001
            existing = self.head(key)
            if existing and existing.sha256 == sha256 and existing.byte_size == byte_size:
                return existing
            raise IOError("immutable capture object write failed") from exc
        stored = self.head(key)
        if stored is None or stored.sha256 != sha256 or stored.byte_size != byte_size:
            raise IOError("capture object verification failed")
        return StoredObject(key, sha256, byte_size, content_type)

    def read(self, key: str) -> bytes:
        try:
            return self.client.get_object(Bucket=self.bucket, Key=self._key(key))["Body"].read()
        except Exception as exc:  # noqa: BLE001
            raise KeyError(key) from exc

    def head(self, key: str) -> StoredObject | None:
        try:
            response = self.client.head_object(Bucket=self.bucket, Key=self._key(key))
        except Exception:  # noqa: BLE001
            return None
        metadata = response.get("Metadata") or {}
        return StoredObject(
            key=_safe_key(key),
            sha256=metadata.get("sha256", ""),
            byte_size=int(response.get("ContentLength") or 0),
            content_type=response.get("ContentType") or "application/octet-stream",
        )

    def exists(self, key: str) -> bool:
        """True when the object is there, False when the store says it is not.

        Any other failure raises. ``head`` returns None for every failure, so a
        store that did not answer looks the same as a missing object; a caller
        that must not take an error for an absence (the attempt records,
        ``capture_attempt_record``) asks here instead.

        Some S3 servers answer 403, not 404, for a missing object unless the
        key may list the bucket. A 403 is therefore settled by listing exactly
        this key; if the listing is refused too, that raises.
        """
        object_key = self._key(key)
        try:
            self.client.head_object(Bucket=self.bucket, Key=object_key)
            return True
        except Exception as exc:  # noqa: BLE001
            if _says_not_found(exc):
                return False
            if not _says_forbidden(exc):
                raise
        listing = self.client.list_objects_v2(Bucket=self.bucket, Prefix=object_key, MaxKeys=1)
        return any(item.get("Key") == object_key for item in listing.get("Contents") or [])

    def list_keys(self, prefix: str) -> list[str]:
        """Keys that start with ``prefix``, without the store's own prefix."""
        full = self._key(prefix)
        strip = f"{self.prefix}/" if self.prefix else ""
        keys: list[str] = []
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=full):
            for item in page.get("Contents") or []:
                key = str(item.get("Key") or "")
                if key.startswith(strip):
                    keys.append(key[len(strip):])
        return sorted(keys)

    def delete(self, key: str) -> bool:
        """Remove one object; see ``LocalCaptureObjectStore.delete``. On a bucket with versioning
        this adds a delete marker and the older versions stay until the bucket's own rules expire them."""
        if self.head(key) is None:
            return False
        self.client.delete_object(Bucket=self.bucket, Key=self._key(key))
        return True

    def _key(self, key: str) -> str:
        safe = _safe_key(key)
        return f"{self.prefix}/{safe}" if self.prefix else safe


_capture_store: CaptureObjectStore | None = None


def get_capture_object_store() -> CaptureObjectStore:
    global _capture_store
    if _capture_store is not None:
        return _capture_store
    if os.getenv("CAPTURE_STORE_BACKEND", "local").lower() == "s3":
        bucket = os.getenv("CAPTURE_S3_BUCKET")
        if not bucket:
            raise RuntimeError("CAPTURE_S3_BUCKET is required for the S3 capture store")
        _capture_store = S3CaptureObjectStore(
            bucket=bucket,
            prefix=os.getenv("CAPTURE_S3_PREFIX", "capture-archive"),
        )
    else:
        _capture_store = LocalCaptureObjectStore(
            os.getenv("CAPTURE_ARCHIVE_DIR", "/tmp/comic_grader_capture_archive")
        )
    return _capture_store


def set_capture_object_store(store: CaptureObjectStore | None) -> None:
    global _capture_store
    _capture_store = store
