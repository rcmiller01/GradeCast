#!/usr/bin/env python3
"""Prepare verified private backups, retire exact completed reviews, or restore.

No deletion is implemented. Prepare is database/object-store read only; retire
and restore require an exact packet digest, explicit database identity and
readback-valid local backups. Production container/host identity must also be
verified by the operator before invoking this CLI.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.services.capture_object_store import get_capture_object_store
from app.services.capture_retirement import (
    RetirementError, apply_retirement, canonical, digest, link_retake, prepare_retirement,
)

RECENT_SCANS = [
    "scan_abd620c2-6ebc-4fd4-8f70-c6d5057fea0c",
    "scan_af168353-da72-4029-af5f-e1fa59af01a1",
]


def write_verified(path, raw):
    with path.open("xb") as stream:
        os.chmod(path, 0o600)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    if path.read_bytes() != raw:
        raise RetirementError("Private backup readback failed")


def verify_backups(packet, directory):
    objects = {obj["sha256"]: obj["byte_size"] for entry in packet["entries"] for obj in entry["objects"]}
    for sha, expected_size in objects.items():
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise RetirementError("Invalid backup object hash")
        path = directory / "objects" / sha
        if path.is_symlink():
            raise RetirementError("Backup object must be a regular private file")
        raw = path.read_bytes()
        if len(raw) != expected_size or hashlib.sha256(raw).hexdigest() != sha:
            raise RetirementError("Private object backup drifted")
    return len(objects)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "retire", "restore", "link-retake"])
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--backup-dir", type=Path, required=True)
    parser.add_argument("--scope-json", type=Path)
    parser.add_argument("--packet-sha256")
    parser.add_argument("--retake-map-json", type=Path)
    args = parser.parse_args()
    if args.action == "prepare" and (not args.scope_json or args.packet_sha256):
        parser.error("prepare requires --scope-json and no --packet-sha256")
    if args.action != "prepare" and (not args.packet_sha256 or args.scope_json):
        parser.error("retire/restore require --packet-sha256 and no --scope-json")
    if (args.action == "link-retake") != bool(args.retake_map_json):
        parser.error("--retake-map-json is required only for link-retake")
    engine = create_engine(os.environ["DATABASE_URL"])
    if engine.dialect.name != "postgresql":
        raise RetirementError("Operator CLI requires explicit PostgreSQL database identity")
    with Session(engine) as db:
        if args.action == "prepare":
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        db.execute(text("SET LOCAL statement_timeout='30s'"))
        db.execute(text("SET LOCAL lock_timeout='5s'"))
        actual = db.execute(text("SELECT current_database()")).scalar_one()
        if actual != args.expected_database:
            raise RetirementError("Database identity mismatch")
        if args.action == "prepare":
            scope = json.loads(args.scope_json.read_text())
            ids = scope["proposed_completed_submission_ids"]
            if scope["proposed_completed_count"] != len(ids):
                raise RetirementError("Scope count mismatch")
            args.backup_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
            objects = args.backup_dir / "objects"
            objects.mkdir(mode=0o700)
            def backup(sha, raw):
                target = objects / sha
                if target.exists():
                    if target.read_bytes() != raw:
                        raise RetirementError("Private backup collision")
                else:
                    write_verified(target, raw)
            packet = prepare_retirement(db, get_capture_object_store(), owner=scope["owner"],
                submission_ids=ids, operation_id=str(uuid4()), backup_object=backup,
                excluded_client_ids=RECENT_SCANS)
            packet["expected_database"] = actual
            packet["source_scope_sha256"] = hashlib.sha256(args.scope_json.read_bytes()).hexdigest()
            write_verified(args.backup_dir / "packet.json", canonical(packet))
            count = verify_backups(packet, args.backup_dir)
            write_verified(args.backup_dir / "BACKUP_VERIFIED.json", canonical({
                "packet_sha256": digest(packet), "submission_count": len(ids), "object_count": count,
                "all_originals_and_referenced_results_read_back": True,
                "contains_full_retirement_preimages": True,
            }))
            directory_fd = os.open(args.backup_dir, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            print(json.dumps({"action": "prepared", "submissions": len(ids), "objects": count,
                              "packet_sha256": digest(packet), "backup_dir": str(args.backup_dir)}))
            db.rollback()
        else:
            packet = json.loads((args.backup_dir / "packet.json").read_text())
            if packet["expected_database"] != actual:
                raise RetirementError("Prepared packet database identity mismatch")
            verify_backups(packet, args.backup_dir)
            if args.action == "link-retake":
                mapping = json.loads(args.retake_map_json.read_text())
                result = link_retake(db, packet, expected_packet_sha256=args.packet_sha256, **mapping)
                db.commit()
                verified = link_retake(db, packet, expected_packet_sha256=args.packet_sha256, **mapping)
                if verified["changed"]:
                    raise RetirementError("Retake link post-commit readback mismatch")
                db.rollback()
                result["post_commit_readback_verified"] = True
                print(json.dumps(result))
                return
            result = apply_retirement(db, packet, action=args.action, expected_packet_sha256=args.packet_sha256)
            db.commit()
            # Fresh post-commit readback: the exact operation must now be wholly idempotent.
            verified = apply_retirement(db, packet, action=args.action, expected_packet_sha256=args.packet_sha256)
            if verified["changed"]:
                db.rollback()
                raise RetirementError("Post-commit retirement receipt coverage mismatch")
            db.rollback()
            result["post_commit_readback_verified"] = True
            print(json.dumps(result))


if __name__ == "__main__":
    main()
