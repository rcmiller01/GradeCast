#!/usr/bin/env python3
"""Pull byte-exact capture bundles to a Mac replica and post receipts.

Deletes come the other way: the node serves a tombstone for each book it deleted (Delete forever,
the 30-day purge, account deletion). The replica removes ``submissions/<id>/`` and posts a receipt,
which the node keeps as proof. That runs on every pass, even when a book fails to sync.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


BASE_URL = os.getenv("CAPTURE_SYNC_BASE_URL", "").rstrip("/")
TOKEN = os.getenv("CAPTURE_SYNC_TOKEN", "")
REPLICA_ID = os.getenv("CAPTURE_REPLICA_ID", "mac-dev-replica")
REPLICA_DIR_RAW = os.getenv("CAPTURE_REPLICA_DIR", "")
REPLICA_DIR = Path(REPLICA_DIR_RAW).expanduser()
# A submission id is a UUID. Anything else (a path, "..") is refused before it reaches the disk.
SUBMISSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,63}")


def request(path: str, method: str = "GET", payload: dict | None = None) -> bytes:
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{BASE_URL}{path}", body, headers, method=method)
    with urllib.request.urlopen(req, timeout=120) as response:
        return response.read()


def write_verified(path: Path, content: bytes, expected_sha: str) -> None:
    actual = hashlib.sha256(content).hexdigest()
    if actual != expected_sha:
        raise RuntimeError(f"hash mismatch for {path.name}: {actual} != {expected_sha}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha:
            raise RuntimeError(f"immutable replica conflict at {path}")
        return
    temporary = path.with_suffix(path.suffix + ".part")
    temporary.write_bytes(content)
    os.replace(temporary, path)


def sync_submission(summary: dict) -> None:
    submission_id = summary["submission_id"]
    root = REPLICA_DIR / "submissions" / submission_id
    bundle = json.loads(request(summary["bundle_path"]))
    object_count = 0
    total_bytes = 0

    for asset in bundle["assets"]:
        extension = ".jpg" if asset["mime_type"] == "image/jpeg" else ".bin"
        filename = f"{asset['slot']}-r{asset['revision']}-{asset['asset_id']}{extension}"
        content = request(asset["download_path"])
        write_verified(root / "originals" / filename, content, asset["sha256"])
        object_count += 1
        total_bytes += len(content)

    manifest_hashes: list[str] = []
    for job in bundle["jobs"]:
        content = request(job["manifest_path"])
        write_verified(root / "pipeline" / f"{job['job_id']}-manifest.json", content, job["manifest_sha256"])
        manifest_hashes.append(job["manifest_sha256"])
        object_count += 1
        total_bytes += len(content)

    for artifact in bundle["artifacts"]:
        if not artifact["download_path"]:
            continue
        content = request(artifact["download_path"])
        expected = artifact["sha256"]
        if not expected:
            raise RuntimeError(f"artifact {artifact['artifact_id']} lacks a hash")
        write_verified(root / "artifacts" / f"{artifact['artifact_id']}.bin", content, expected)
        object_count += 1
        total_bytes += len(content)

    bundle_bytes = json.dumps(bundle, indent=2, sort_keys=True).encode() + b"\n"
    bundle_path = root / "bundle.json"
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    bundle_path.write_bytes(bundle_bytes)
    if not manifest_hashes:
        raise RuntimeError(f"submission {submission_id} has no immutable manifest")
    receipt = {
        "replica_id": REPLICA_ID,
        "manifest_sha256": manifest_hashes[0],
        "object_count": object_count,
        "total_bytes": total_bytes,
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }
    request(
        f"/capture-sync/submissions/{submission_id}/replication-receipts",
        method="POST",
        payload=receipt,
    )
    print(f"protected {submission_id}: {object_count} objects, {total_bytes} bytes")


def remove_submission(submission_id: str) -> int:
    """Delete the replica's copy of one submission. Returns how many files it held (0 if none)."""
    if not isinstance(submission_id, str) or not SUBMISSION_ID.fullmatch(submission_id):
        raise RuntimeError(f"refusing to delete: {submission_id!r} is not a plain submission id")
    root = REPLICA_DIR / "submissions" / submission_id
    if root.is_symlink():
        raise RuntimeError(f"refusing to delete: {root} is a link")
    if not root.exists():
        return 0
    files = sum(1 for path in root.rglob("*") if path.is_file() or path.is_symlink())
    shutil.rmtree(root)
    if root.exists():
        raise RuntimeError(f"replica copy still present at {root}")
    return files


def apply_deletions() -> int:
    """Remove every book the node deleted and confirm each. Returns how many were confirmed."""
    confirmed: set[str] = set()
    while True:
        waiting = json.loads(request("/capture-sync/deletions?limit=200"))["deletions"]
        if not waiting:
            return len(confirmed)
        for item in waiting:
            if item["deletion_id"] in confirmed:
                raise RuntimeError("capture sync server still lists a deletion it confirmed")
            files = remove_submission(item["submission_id"])
            request(item["receipt_path"], method="POST", payload={
                "replica_id": REPLICA_ID,
                "files_removed": files,
                "verified_at": datetime.now(timezone.utc).isoformat(),
            })
            confirmed.add(item["deletion_id"])
            print(f"deleted {item['submission_id']}: {files} files")


def sync_pending() -> None:
    # Drain pending inventory, rather than repeatedly selecting the first 200
    # already-protected rows and starving later books. A newly ingested result
    # clears protected_at and is eligible for a subsequent receipt.
    while True:
        payload = json.loads(request("/capture-sync/submissions?limit=200&pending_only=true"))
        if any("protected_at" not in item for item in payload["submissions"]):
            raise RuntimeError("capture sync server lacks independent protection state")
        pending = [item for item in payload["submissions"] if not item.get("protected_at")]
        if not pending:
            break
        for submission in pending:
            sync_submission(submission)


def main() -> int:
    if not BASE_URL.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        raise SystemExit("CAPTURE_SYNC_BASE_URL must use HTTPS or loopback HTTP")
    if len(TOKEN.encode()) < 32 or not REPLICA_DIR_RAW:
        raise SystemExit("CAPTURE_SYNC_TOKEN and CAPTURE_REPLICA_DIR are required")
    try:
        sync_pending()
    finally:
        # After the sync, so a book deleted while it was being pulled goes too; and even when a
        # sync failed, so one bad book never holds back a delete.
        apply_deletions()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (urllib.error.URLError, RuntimeError, ValueError) as exc:
        print(f"capture sync failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
