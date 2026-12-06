#!/usr/bin/env python3
"""Reconcile explicitly scoped phone backups and read-only server exports.

No network/device access, archive extraction, or database writes. Public output
contains allowlisted aggregate values only. --private-receipt is optional and
contains identifiers, file hashes and paths; keep it outside the repository.
Stored historic shutter labels are counted without asserting camera provenance.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import tarfile
from typing import Any

from app.models.capture import CaptureEventInput
from scripts.report_capture_readiness_census import (
    ACQUISITION_EVENT_TYPES, ACQUISITION_SLOTS, build_census,
)

PLAN = "five_view_acquisition_v1"
SOURCES = {"android_photo_library", "android_stock_camera_selected_photo", "android_system_camera"}
SHA = re.compile(r"[0-9a-f]{64}\Z")
CLIENT = re.compile(r"scan_[a-zA-Z0-9-]+\Z")


class EvidenceError(ValueError):
    """Messages deliberately exclude private input values."""


def require(condition: bool, code: str) -> None:
    if not condition:
        raise EvidenceError(code)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_phone(backup: Path, clients: list[str]) -> dict[str, Any]:
    """Read scoped metadata in memory; never unpack a phone archive."""
    require(bool(clients) and len(set(clients)) == len(clients), "invalid_client_scope")
    require(all(CLIENT.fullmatch(client) for client in clients), "invalid_client_scope")
    with tarfile.open(backup) as archive:
        members = {m.name: m for m in archive.getmembers()}
        require(len(members) == len(archive.getmembers()), "duplicate_archive_member")

        def read(name: str) -> Any:
            member = members.get(name)
            require(member is not None and member.isfile() and member.size <= 10_000_000, "missing_or_invalid_phone_metadata")
            try:
                return json.load(archive.extractfile(member))
            except (ValueError, TypeError):
                raise EvidenceError("invalid_phone_json") from None

        sessions, links, receipts, retained = {}, {}, [], {}
        for client in clients:
            sessions[client] = read(f"files/capture_sessions/capture_session_{client}.json")
            links[client] = read(f"files/capture_submission_links/capture_link_{client}.json")
            for slot in sessions[client]["slots"]:
                path = slot.get("evidence", {}).get("canonicalPath", "")
                if "/files/" not in path:
                    continue
                member = members.get("files/" + path.split("/files/", 1)[1])
                if member is not None:
                    require(member.isfile(), "invalid_retained_file")
                    retained[path] = {"sha256": hashlib.file_digest(archive.extractfile(member), "sha256").hexdigest(), "sizeBytes": member.size}
        for name in members:
            if name.startswith("files/stock_camera_requests/") and name.endswith(".json"):
                receipt = read(name)
                if receipt.get("recordName") in clients:
                    receipts.append(receipt)
        ledger = read("files/telemetry/acquisition_events.json")
        require(isinstance(ledger, list), "invalid_phone_event_ledger")
        return {"sessions": sessions, "links": links, "receipts": receipts,
                "retained": retained, "local_ledger_empty": len(ledger) == 0}


def reconcile(phone: dict[str, Any], server: dict[str, Any], clients: list[str], expected_image: str) -> tuple[dict, dict]:
    require(bool(clients) and len(set(clients)) == len(clients), "invalid_client_scope")
    require(server.get("transaction_read_only") == "on", "unverified_read_only_export")
    require(server.get("verified_api_image") == expected_image and bool(re.fullmatch(r"sha256:[0-9a-f]{64}", expected_image)), "api_image_mismatch")
    rows = server.get("rows", [])
    require(len(rows) == len(clients) and {r.get("client_submission_id") for r in rows} == set(clients), "server_scope_mismatch")
    groups: dict[str, dict] = {}
    private = {"joins": [], "verified_api_image": expected_image}
    all_events: list[dict] = []
    seen_ids: dict[str, dict] = {}
    duplicate_rows = 0
    for row in rows:
        client = row["client_submission_id"]
        session, link = phone["sessions"][client], phone["links"][client]
        require(row["capture_plan"] == session["effectivePlan"]["name"] == link["payload"]["slotPlan"] == PLAN, "plan_mismatch")
        require(session["recordName"] == link["recordName"] == link["payload"]["comicId"] == client, "scan_identity_mismatch")
        require(link["phase"] == "ENQUEUED", "handoff_not_enqueued")
        slots = session["slots"]
        assets = [asset for asset in row["assets"] if asset["state"] == "current"]
        require(len(slots) == len(assets) == 5 and {s["slotId"] for s in slots} == set(ACQUISITION_SLOTS) == {a["slot"] for a in assets}, "final_slot_set_mismatch")
        require(set(link["payload"]["filesBySlot"]) == set(link["payload"]["acceptedSlotIds"]) == set(ACQUISITION_SLOTS), "handoff_slot_set_mismatch")
        sources = {a["capture_metadata"].get("capture_source") for a in assets}
        require(len(sources) == 1 and sources <= SOURCES, "unsupported_or_mixed_final_sources")
        source = next(iter(sources))
        group = groups.setdefault(source, {"scan_count": 0, "final_views": 0, "retained_capture_bytes_verified": 0, "capture_bytes_absent": 0, "complete_jobs": 0, "events": [], "attempts": Counter(), "accepted_joined": 0, "archive_joined": 0, "missing_session_started": 0, "unrepresented_sequence_numbers": 0, "historical_final_shutter_labels": 0})
        group["scan_count"] += 1
        group["complete_jobs"] += sum(j["state"] == "complete" for j in row["jobs"])
        events, sequences = [], set()
        for raw in row["events"]:
            require(raw.get("event_type") in ACQUISITION_EVENT_TYPES, "unsupported_event_type")
            try:
                event = CaptureEventInput.model_validate({k: v for k, v in raw.items() if k != "received_at"}).model_dump(mode="json")
            except ValueError:
                raise EvidenceError("invalid_private_or_untyped_event") from None
            canonical = {"submission_id": row["id"], "capture_plan": PLAN, **event}
            old = seen_ids.get(event["event_id"])
            if old is not None:
                require(old == canonical, "conflicting_event_id")
                duplicate_rows += 1
                continue
            require(event["sequence"] not in sequences, "conflicting_event_sequence")
            sequences.add(event["sequence"])
            seen_ids[event["event_id"]] = canonical
            events.append(canonical)
        group["events"].extend(events)
        all_events.extend(events)
        group["missing_session_started"] += int(not any(e["event_type"] == "session_started" for e in events))
        # The sequence starts at one in the Android acquisition ledger. Missing
        # numbers also include non-event scan-state transitions; they are not
        # reconstructed event types, missing-event counts, or lost ACKs.
        group["unrepresented_sequence_numbers"] += max(0, max(sequences) - len(sequences)) if sequences else 0
        for slot in slots:
            require(slot["capture"] == "Accepted" and not slot.get("retakePending"), "final_view_not_accepted")
            slot_id, evidence, attempt = slot["slotId"], slot["evidence"], slot["attemptOrdinal"]
            require(type(attempt) is int and 1 <= attempt <= 100, "invalid_final_attempt")
            handoff = link["payload"]["filesBySlot"][slot_id]
            asset = next(a for a in assets if a["slot"] == slot_id)
            sha = evidence.get("sha256", "")
            require(bool(SHA.fullmatch(sha)) and sha == handoff.get("sha256") == asset.get("sha256") == asset["capture_metadata"].get("app_sha256"), "final_hash_mismatch")
            require(type(evidence.get("sizeBytes")) is int and evidence["sizeBytes"] > 0 and evidence["sizeBytes"] == handoff.get("sizeBytes") == asset.get("byte_size"), "final_size_mismatch")
            require(evidence["canonicalPath"] == handoff.get("canonicalPath"), "final_path_mismatch")
            receipts = [r for r in phone["receipts"] if r.get("recordName") == client and r.get("slotId") == slot_id and r.get("path") == evidence["canonicalPath"] and r.get("state") == "sealed"]
            require(bool(receipts) and all(r.get("sha256") == sha and r.get("source") == source for r in receipts), "sealed_receipt_mismatch")
            retained = phone["retained"].get(evidence["canonicalPath"])
            if retained:
                require(retained == {"sha256": sha, "sizeBytes": evidence["sizeBytes"]}, "retained_bytes_mismatch")
            group["retained_capture_bytes_verified" if retained else "capture_bytes_absent"] += 1
            group["final_views"] += 1
            group["attempts"][(slot_id, attempt)] += 1
            joined = Counter(e["event_type"] for e in events if e["payload"].get("slot") == slot_id and e["payload"].get("attempt") == attempt)
            group["accepted_joined"] += int(joined["review_accepted"] > 0)
            group["archive_joined"] += int(joined["archive_receipt_verified"] > 0)
            if source != "android_system_camera":
                group["historical_final_shutter_labels"] += joined["shutter_completed"]
            private["joins"].append({"client_submission_id": client, "submission_id": row["id"], "slot": slot_id, "attempt": attempt, "delivered_selected_sha256": sha, "source": source, "sealed_receipts": len(receipts), "retained_capture_bytes_verified": bool(retained)})
    source_rows = []
    for source, group in sorted(groups.items()):
        events = group.pop("events")
        attempts = group.pop("attempts")
        counts = Counter(e["event_type"] for e in events)
        source_rows.append({"final_asset_source": source, **group,
            "stored_event_counts": {kind: counts[kind] for kind in ACQUISITION_EVENT_TYPES},
            "final_attempts": [{"slot": slot, "attempt": attempt, "count": count} for (slot, attempt), count in sorted(attempts.items())],
            "census": build_census(events)})
    return {"schema_version": 1, "scope": "explicitly_selected_real_phone_scans", "scan_count": len(rows), "server_unique_typed_events": len(all_events), "identical_duplicate_export_rows_ignored": duplicate_rows,
        "local_acquisition_ledger_empty": phone["local_ledger_empty"],
        "upload_ack_completeness": "UNPROVEN_WITHOUT_PREUPLOAD_EVENT_IDS_AND_ACK_RECEIPTS",
        "provider_original_byte_identity": "NOT_ESTABLISHED_BY_DELIVERED_SELECTED_HASHES",
        "camera_authenticity": "NOT_ESTABLISHED_BY_HISTORICAL_SHUTTER_LABELS",
        "source_groups": source_rows, "census": build_census(all_events)}, private


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phone-backup", type=Path, required=True)
    parser.add_argument("--server-export", type=Path, required=True)
    parser.add_argument("--client-id", action="append", required=True)
    parser.add_argument("--expected-api-image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--private-receipt", type=Path)
    args = parser.parse_args()
    try:
        phone = read_phone(args.phone_backup, args.client_id)
        public, private = reconcile(phone, json.loads(args.server_export.read_text()), args.client_id, args.expected_api_image)
    except (EvidenceError, KeyError, TypeError, ValueError, OSError, tarfile.TarError) as error:
        print(json.dumps({"status": "REJECTED", "reason": str(error) if isinstance(error, EvidenceError) else "invalid_evidence_input"}))
        return 1
    args.output.write_text(json.dumps(public, indent=2, sort_keys=True) + "\n")
    if args.private_receipt:
        private["inputs"] = {str(path): digest(path) for path in (args.phone_backup, args.server_export)}
        args.private_receipt.write_text(json.dumps(private, indent=2, sort_keys=True) + "\n")
        args.private_receipt.chmod(0o600)
    print(json.dumps({"status": "VERIFIED_METADATA_JOIN", "scan_count": public["scan_count"], "typed_events": public["server_unique_typed_events"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
