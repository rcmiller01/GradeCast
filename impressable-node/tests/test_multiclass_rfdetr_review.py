"""Synthetic detector outputs exercise the new multiclass health contract."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image
from app.harness.agents import MultiClassRFDETRAgent
from app.models.premium import ViewSlot
from tests.private_files import needs_private


UNIFIED_CLASS_NAMES = [
    'color_fading', 'corner_wear', 'crease_bend', 'detached_cover', 'foxing',
    'missing_piece', 'spine_issue', 'stain', 'staple_issue', 'surface_wear',
    'tape', 'tear_chip', 'water_damage', 'writing_marking',
]
UNIFIED_PER_CLASS = {'ap50_by_class': {name: .8 for name in UNIFIED_CLASS_NAMES}}


class Predictions(SimpleNamespace):
    def __len__(self):
        return len(self.confidence)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,expected', [('positive', 'succeeded'), ('empty', 'empty'), ('error', 'failed'), ('invalid', 'failed')])
async def test_multiclass_records_health(monkeypatch, mode, expected):
    agent = MultiClassRFDETRAgent(model_path='unused', emit_class_names=['staple_issue'], num_classes=14)
    monkeypatch.setattr(agent, '_load_model', lambda: object())
    def predict(*args, **kwargs):
        if mode == 'error':
            raise RuntimeError('synthetic failure')
        if mode == 'invalid':
            return object()
        positive = mode == 'positive'
        return Predictions(xyxy=np.array([[1, 1, 10, 10]] if positive else []),
                           confidence=np.array([.8] if positive else []),
                           class_id=np.array([8] if positive else []))
    monkeypatch.setattr(agent, '_predict_with_temp_file', predict)
    result = await agent.detect(Image.new('RGB', (20, 20)), ViewSlot.FRONT_FLAT)
    assert agent.last_detection_health['outcome'] == expected
    assert bool(result) == (mode == 'positive')


def test_unified_manifest_rejects_hash_drift_before_replacing_specialists(tmp_path, monkeypatch):
    import hashlib
    import json
    from app.services import harness_pipeline as pipeline
    checkpoint = tmp_path / 'checkpoint_best_regular.pth'
    checkpoint.write_bytes(b'synthetic checkpoint')
    manifest = {'backend': 'rfdetr', 'multi_class': True, 'num_classes': 14,
                'emit_classes': ['staple_issue'], 'metrics': {'map50': .8},
                'class_names': UNIFIED_CLASS_NAMES, 'train_pool_hash': 'a' * 64,
                'per_class_eval': UNIFIED_PER_CLASS,
                'best_checkpoint_sha256': hashlib.sha256(checkpoint.read_bytes()).hexdigest()}
    (tmp_path / 'run_manifest.json').write_text(json.dumps(manifest))
    monkeypatch.setenv('PREMIUM_RFDETR_SPECIALIST_DIR', str(tmp_path))
    assert len(pipeline._load_rfdetr_specs()) == 1
    checkpoint.write_bytes(b'different checkpoint')
    assert pipeline._load_rfdetr_specs() == []
    manifest['num_classes'] = 'invalid'
    (tmp_path / 'run_manifest.json').write_text(json.dumps(manifest))
    assert pipeline._load_rfdetr_specs() == []


def test_specialist_override_also_loads_sibling_unified_run(tmp_path, monkeypatch):
    import hashlib
    import json
    from app.services import harness_pipeline as pipeline

    model_root = tmp_path / 'app-models'
    runs_root = model_root / 'runs'
    specialist_root = runs_root / 'specialists_v7_combined'
    specialist_root.mkdir(parents=True)
    unified_root = runs_root / 'unified_flat_v3_152'
    unified_root.mkdir()
    checkpoint_relative = Path('models/unified_flat/checkpoint_best_total.pth')
    checkpoint = model_root / checkpoint_relative
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_bytes(b'synthetic unified checkpoint')
    (unified_root / 'run_manifest.json').write_text(json.dumps({
        'backend': 'rfdetr',
        'multi_class': True,
        'num_classes': 14,
        'emit_classes': ['staple_issue'],
        'metrics': {'map50': .8},
        'class_names': UNIFIED_CLASS_NAMES,
        'train_pool_hash': 'a' * 64,
        'per_class_eval': UNIFIED_PER_CLASS,
        'best_checkpoint_path': str(checkpoint_relative),
        'best_checkpoint_sha256': hashlib.sha256(checkpoint.read_bytes()).hexdigest(),
    }))
    monkeypatch.setenv('PREMIUM_RFDETR_SPECIALIST_DIR', str(specialist_root))

    specs = pipeline._load_rfdetr_specs()

    assert len(specs) == 1
    assert specs[0].checkpoint_path == checkpoint
    assert specs[0].emit_classes == ('staple_issue',)


def test_unified_manifest_requires_taxonomy_but_not_training_provenance(tmp_path, monkeypatch):
    import hashlib
    import json
    from app.services import harness_pipeline as pipeline

    checkpoint = tmp_path / 'checkpoint_best_regular.pth'
    checkpoint.write_bytes(b'synthetic checkpoint')
    manifest = {
        'backend': 'rfdetr', 'multi_class': True, 'num_classes': 14,
        'emit_classes': ['staple_issue'], 'metrics': {'map50': .8},
        'best_checkpoint_sha256': hashlib.sha256(checkpoint.read_bytes()).hexdigest(),
    }
    (tmp_path / 'run_manifest.json').write_text(json.dumps(manifest))
    monkeypatch.setenv('PREMIUM_RFDETR_SPECIALIST_DIR', str(tmp_path))

    assert pipeline._load_rfdetr_specs() == []
    manifest['class_names'] = UNIFIED_CLASS_NAMES
    manifest['train_pool_hash'] = None
    # Historical evaluation labels need not define the runtime class head.
    manifest['per_class_eval'] = {'ap50_by_class': {'stale_label': .9}}
    (tmp_path / 'run_manifest.json').write_text(json.dumps(manifest))
    assert len(pipeline._load_rfdetr_specs()) == 1
    manifest['class_names'] = list(reversed(UNIFIED_CLASS_NAMES))
    (tmp_path / 'run_manifest.json').write_text(json.dumps(manifest))
    assert pipeline._load_rfdetr_specs() == []


def test_unified_manifest_class_order_matches_runtime_decoder():
    from app.harness.agents import _UNIFIED_CLASS_ID_TO_NAME
    from app.services import harness_pipeline as pipeline

    decoded_order = tuple(
        _UNIFIED_CLASS_ID_TO_NAME[index]
        for index in range(len(_UNIFIED_CLASS_ID_TO_NAME))
    )
    assert pipeline._UNIFIED_RFDETR_CLASS_NAMES == decoded_order


@needs_private("runs/unified_flat_v3_152/run_manifest.json")
def test_repo_unified_manifest_binds_to_exact_checkpoint():
    from app.services import harness_pipeline as pipeline

    repo_root = Path(__file__).resolve().parents[2]
    manifest = json.loads(
        (repo_root / 'runs/unified_flat_v3_152/run_manifest.json').read_text()
    )
    checkpoint = repo_root / manifest['best_checkpoint_path']
    expected_sha = manifest['best_checkpoint_sha256']

    # The tracked manifest must always carry a complete, runtime-compatible
    # binding: a repo-relative checkpoint path under the ignored models tree,
    # a full SHA-256, and the exact ordered class list the decoder expects.
    assert not Path(manifest['best_checkpoint_path']).is_absolute()
    assert Path(manifest['best_checkpoint_path']).parts[0] == 'models'
    assert isinstance(expected_sha, str)
    assert len(expected_sha) == 64
    assert int(expected_sha, 16) >= 0
    assert tuple(manifest['class_names']) == pipeline._UNIFIED_RFDETR_CLASS_NAMES

    if not checkpoint.is_file():
        # Checkpoint binaries are intentionally unversioned (see .gitignore
        # `/models/`); they exist only on the owner's training/GPU hosts. The
        # byte-level hash check runs there and is reported as an explicit skip
        # in every checkout that lacks the file, including CI.
        pytest.skip(
            'Unified checkpoint bytes are not distributed with the repository: '
            f'{manifest["best_checkpoint_path"]}'
        )
    with checkpoint.open('rb') as checkpoint_file:
        actual_sha = hashlib.file_digest(checkpoint_file, 'sha256').hexdigest()
    assert actual_sha == expected_sha


def _unified_and_writing_specialist(tmp_path):
    import hashlib
    import json

    model_root = tmp_path / 'app-models'
    runs_root = model_root / 'runs'
    specialist_root = runs_root / 'specialists_20261106_writing'
    writing_root = specialist_root / 'writing_marking'
    writing_root.mkdir(parents=True)
    (writing_root / 'checkpoint_best_regular.pth').write_bytes(b'synthetic writing checkpoint')
    (writing_root / 'run_manifest.json').write_text(json.dumps({
        'backend': 'rfdetr',
        'slot': 'writing_marking',
        'version': 'relabel_ck1k_minor_finetune_large',
        'model_variant': 'RFDETRLarge',
        'best_metrics': {'val/mAP_50': .66},
    }))
    unified_root = runs_root / 'unified_flat_v3_152'
    unified_root.mkdir()
    checkpoint_relative = Path('models/unified_flat/checkpoint_best_total.pth')
    checkpoint = model_root / checkpoint_relative
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_bytes(b'synthetic unified checkpoint')
    (unified_root / 'run_manifest.json').write_text(json.dumps({
        'backend': 'rfdetr',
        'multi_class': True,
        'num_classes': 14,
        'emit_classes': ['staple_issue', 'writing_marking'],
        'metrics': {'map50': .8},
        'class_names': UNIFIED_CLASS_NAMES,
        'per_class_eval': UNIFIED_PER_CLASS,
        'best_checkpoint_path': str(checkpoint_relative),
        'best_checkpoint_sha256': hashlib.sha256(checkpoint.read_bytes()).hexdigest(),
    }))
    return specialist_root, writing_root / 'checkpoint_best_regular.pth'


def test_unified_exclude_hands_writing_to_its_specialist(tmp_path, monkeypatch):
    from app.services import harness_pipeline as pipeline

    specialist_root, writing_checkpoint = _unified_and_writing_specialist(tmp_path)
    monkeypatch.setenv('PREMIUM_RFDETR_SPECIALIST_DIR', str(specialist_root))
    monkeypatch.setenv('PREMIUM_RFDETR_UNIFIED_EXCLUDE', 'writing_marking')

    specs = pipeline._load_rfdetr_specs()

    unified = [s for s in specs if s.emit_classes]
    writing = [s for s in specs if not s.emit_classes and s.class_name == 'writing_marking']
    assert [s.emit_classes for s in unified] == [('staple_issue',)]
    assert len(writing) == 1
    assert writing[0].checkpoint_path == writing_checkpoint
    assert writing[0].model_variant == 'RFDETRLarge'


def test_unified_exclude_unset_keeps_todays_suppression(tmp_path, monkeypatch):
    from app.services import harness_pipeline as pipeline

    specialist_root, _ = _unified_and_writing_specialist(tmp_path)
    monkeypatch.setenv('PREMIUM_RFDETR_SPECIALIST_DIR', str(specialist_root))
    monkeypatch.delenv('PREMIUM_RFDETR_UNIFIED_EXCLUDE', raising=False)

    specs = pipeline._load_rfdetr_specs()

    assert len(specs) == 1
    assert specs[0].emit_classes == ('staple_issue', 'writing_marking')
