import copy
import hashlib
import io
import json
import tarfile

import pytest

from scripts.reconcile_capture_acquisition_evidence import EvidenceError, PLAN, read_phone, reconcile
from scripts.report_capture_readiness_census import ACQUISITION_SLOTS

IMAGE = 'sha256:' + 'a' * 64
CLIENT = 'scan_private-test'


def fixture(source='android_photo_library'):
    slots, assets, receipts, files, events = [], [], [], {}, []
    for index, slot in enumerate(ACQUISITION_SLOTS):
        evidence = {'canonicalPath': f'/data/data/private/files/captures/{slot}.jpg', 'sha256': hashlib.sha256(slot.encode()).hexdigest(), 'sizeBytes': len(slot)}
        slots.append({'slotId': slot, 'capture': 'Accepted', 'attemptOrdinal': 1, 'evidence': evidence})
        files[slot] = copy.deepcopy(evidence)
        assets.append({'slot': slot, 'state': 'current', 'sha256': evidence['sha256'], 'byte_size': len(slot), 'capture_metadata': {'capture_source': source, 'app_sha256': evidence['sha256'], 'private_metadata': 'never-copy'}})
        receipts.append({'recordName': CLIENT, 'slotId': slot, 'path': evidence['canonicalPath'], 'state': 'sealed', 'sha256': evidence['sha256'], 'source': source})
        for kind in ('review_accepted', 'archive_receipt_verified'):
            events.append({'event_id': f'private-{index}-{kind}', 'sequence': len(events) + 2, 'event_type': kind, 'payload': {'contract_version': 'acquisition_event_v1', 'slot': slot, 'attempt': 1, 'facts': {'review_outcome': 'ACCEPTED_COMPLETE'} if kind == 'review_accepted' else {}}, 'received_at': 'private-timestamp'})
    phone = {'sessions': {CLIENT: {'recordName': CLIENT, 'effectivePlan': {'name': PLAN}, 'slots': slots}}, 'links': {CLIENT: {'recordName': CLIENT, 'phase': 'ENQUEUED', 'payload': {'comicId': CLIENT, 'slotPlan': PLAN, 'acceptedSlotIds': list(ACQUISITION_SLOTS), 'filesBySlot': files}}}, 'receipts': receipts, 'retained': {}, 'local_ledger_empty': True}
    server = {'verified_api_image': IMAGE, 'transaction_read_only': 'on', 'rows': [{'id': 'private-submission', 'client_submission_id': CLIENT, 'capture_plan': PLAN, 'assets': assets, 'events': events, 'jobs': [{'state': 'complete'}]}]}
    return phone, server


def test_supplied_photo_join_never_fabricates_shutter_ack_or_provider_identity():
    phone, server = fixture()
    public, private = reconcile(phone, server, [CLIENT], IMAGE)
    group = public['source_groups'][0]
    assert group['final_views'] == group['accepted_joined'] == group['archive_joined'] == 5
    assert group['stored_event_counts']['shutter_completed'] == 0
    assert group['missing_session_started'] == group['unrepresented_sequence_numbers'] == 1
    assert group['capture_bytes_absent'] == 5
    assert public['upload_ack_completeness'].startswith('UNPROVEN')
    assert public['provider_original_byte_identity'].startswith('NOT_ESTABLISHED')
    assert all(x['scorer_support'] is None and x['status'] == 'WAITING_FOR_DATA' for x in public['census']['linker_scorer_support'])
    output = json.dumps(public)
    for forbidden in ('private', 'never-copy', phone['receipts'][0]['sha256']):
        assert forbidden not in output
    assert private['joins'][0]['client_submission_id'] == CLIENT


def test_historical_selected_source_keeps_stored_shutter_label_without_camera_claim():
    phone, server = fixture('android_stock_camera_selected_photo')
    event = copy.deepcopy(server['rows'][0]['events'][1])
    event.update(event_id='historical-shutter', sequence=12, event_type='shutter_completed')
    server['rows'][0]['events'].append(event)
    public, _ = reconcile(phone, server, [CLIENT], IMAGE)
    assert public['source_groups'][0]['historical_final_shutter_labels'] == 1
    assert public['camera_authenticity'].startswith('NOT_ESTABLISHED')


def test_duplicate_export_event_deduplicates_but_repeated_receipt_with_new_id_is_counted():
    phone, server = fixture()
    event = server['rows'][0]['events'][1]
    server['rows'][0]['events'].append(copy.deepcopy(event))
    repeated = copy.deepcopy(event)
    repeated.update(event_id='retry-receipt', sequence=12)
    server['rows'][0]['events'].append(repeated)
    public, _ = reconcile(phone, server, [CLIENT], IMAGE)
    assert public['identical_duplicate_export_rows_ignored'] == 1
    assert public['server_unique_typed_events'] == 11
    assert public['source_groups'][0]['stored_event_counts']['archive_receipt_verified'] == 6
    assert public['source_groups'][0]['archive_joined'] == 5


@pytest.mark.parametrize('corruption,reason', [
    ('asset_hash', 'final_hash_mismatch'), ('receipt_hash', 'sealed_receipt_mismatch'),
    ('asset_size', 'final_size_mismatch'), ('handoff_path', 'final_path_mismatch'),
    ('retained_hash', 'retained_bytes_mismatch'), ('identity', 'scan_identity_mismatch'),
    ('private_payload', 'invalid_private_or_untyped_event'), ('source', 'unsupported_or_mixed_final_sources'),
    ('duplicate_id', 'conflicting_event_id'), ('duplicate_sequence', 'conflicting_event_sequence'),
    ('image', 'api_image_mismatch'), ('transaction', 'unverified_read_only_export'),
])
def test_rejects_broken_integrity_or_privacy_without_echoing_input(corruption, reason):
    phone, server = fixture()
    row = server['rows'][0]
    if corruption == 'asset_hash': row['assets'][0]['sha256'] = 'sensitive-hash'
    if corruption == 'receipt_hash': phone['receipts'][0]['sha256'] = 'sensitive-hash'
    if corruption == 'asset_size': row['assets'][0]['byte_size'] += 1
    if corruption == 'handoff_path': phone['links'][CLIENT]['payload']['filesBySlot'][ACQUISITION_SLOTS[0]]['canonicalPath'] = 'sensitive-path'
    if corruption == 'retained_hash': phone['retained'][phone['receipts'][0]['path']] = {'sha256': 'sensitive-hash', 'sizeBytes': 10}
    if corruption == 'identity': phone['links'][CLIENT]['recordName'] = 'sensitive-id'
    if corruption == 'private_payload': row['events'][0]['payload']['title'] = 'sensitive-title'
    if corruption == 'source': row['assets'][0]['capture_metadata']['capture_source'] = 'sensitive-source'
    if corruption == 'duplicate_id':
        bad = copy.deepcopy(row['events'][0]); bad['sequence'] = 99; row['events'].append(bad)
    if corruption == 'duplicate_sequence': row['events'][1]['sequence'] = row['events'][0]['sequence']
    if corruption == 'image': server['verified_api_image'] = 'sensitive-image'
    if corruption == 'transaction': server['transaction_read_only'] = 'off'
    with pytest.raises(EvidenceError, match=reason) as error:
        reconcile(phone, server, [CLIENT], IMAGE)
    assert 'sensitive' not in str(error.value)


def test_absent_final_attempt_event_is_reported_without_borrowing_previous_attempt():
    phone, server = fixture()
    phone['sessions'][CLIENT]['slots'][0]['attemptOrdinal'] = 9
    public, _ = reconcile(phone, server, [CLIENT], IMAGE)
    assert public['source_groups'][0]['accepted_joined'] == 4
    assert public['source_groups'][0]['archive_joined'] == 4


def test_tar_reader_scopes_metadata_and_verifies_retained_bytes_without_extraction(tmp_path):
    phone, _ = fixture()
    archive_path = tmp_path / 'phone.tar'
    with tarfile.open(archive_path, 'w') as archive:
        entries = {
            f'files/capture_sessions/capture_session_{CLIENT}.json': phone['sessions'][CLIENT],
            f'files/capture_submission_links/capture_link_{CLIENT}.json': phone['links'][CLIENT],
            'files/telemetry/acquisition_events.json': [],
        }
        entries.update({f'files/stock_camera_requests/{i}.json': receipt for i, receipt in enumerate(phone['receipts'])})
        for name, value in entries.items():
            data = json.dumps(value).encode(); info = tarfile.TarInfo(name); info.size = len(data); archive.addfile(info, io.BytesIO(data))
        data = b'front_flat'; info = tarfile.TarInfo('files/captures/front_flat.jpg'); info.size = len(data); archive.addfile(info, io.BytesIO(data))
        # A malicious unrelated member is not extracted or opened.
        data = b'private'; info = tarfile.TarInfo('../secret'); info.size = len(data); archive.addfile(info, io.BytesIO(data))
    read = read_phone(archive_path, [CLIENT])
    assert len(read['retained']) == 1
    assert read['retained'][phone['receipts'][0]['path']]['sha256'] == phone['receipts'][0]['sha256']
    assert not (tmp_path / 'files').exists()
