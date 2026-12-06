"""Provider responses are synthetic; no network, OCR model or source photos."""
import json
from types import SimpleNamespace
from hashlib import sha256

import httpx
import pytest
from PIL import Image
from pydantic import ValidationError

from app.models.ocr_diagnostics import OCRResponseDiagnostics
from app.models.premium import CoverIdentityEvidence, IdentityMatchVerdict
from app.services.cover_identity_ocr import extract_cover_identity
from app.services.cover_identity_ocr import get_default_cover_identity_ocr_provider
from app.core.config import settings
from app.services.cover_identity_validation import _verdict_from_result
from app.services.ocr_response_diagnostics import classify_completion
from app.services.slab_ocr import LMStudioSlabOCRProvider, OpenRouterGemmaSlabOCRProvider

SECRET = 'SECRET_PROVIDER_BODY_must_not_be_saved'
VALID = json.dumps({'fields': {'series_title': {'text': 'Batman', 'confidence': .9}, 'issue_number': {'text': '253', 'confidence': .8}}})


def envelope(text, finish='stop'):
    return {'choices': [{'message': {'content': text}, 'finish_reason': finish}], 'usage': {'completion_tokens': 19}}


def provider(kind, client):
    return OpenRouterGemmaSlabOCRProvider(api_key='synthetic-test-key', model='unchanged-model', client=client) if kind == 'openrouter' else LMStudioSlabOCRProvider(model='unchanged-model', base_url='https://fixture.invalid/v1', client=client)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['openrouter', 'lmstudio'])
@pytest.mark.parametrize('force_length', [False, True])
@pytest.mark.parametrize('fusion', [False, True])
async def test_raw_cover_budget_handles_long_identity_but_rejects_truncation(
    kind, force_length, fusion, tmp_path, monkeypatch,
):
    monkeypatch.setenv('SLAB_OCR_PROVIDER', kind)
    monkeypatch.setenv('INTAKE_RAW_OCR_MODEL', 'synthetic-raw-model')
    monkeypatch.setenv('INTAKE_IDENTITY_OCR_FUSION_ENABLED', '1' if fusion else '0')
    if fusion:
        import app.services.local_ocr as local_ocr
        async def local_run(*args, **kwargs):
            return SimpleNamespace(result=SimpleNamespace(regions=[]), barcode=None, engine_identity='synthetic-local', latency_ms=1)
        monkeypatch.setattr(local_ocr, 'extract_local_cover_ocr', local_run)
    monkeypatch.setattr(settings, 'OPENROUTER_API_KEY', 'synthetic-key')
    image = tmp_path / 'cover.jpg'
    Image.new('RGB', (80, 120)).save(image)
    requests = []

    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, json={'data': [{'id': 'synthetic-raw-model'}]})
        body = json.loads(request.content)
        requests.append(body)
        # Model a response that needs more than the slab-label budget.
        truncated = force_length or body['max_tokens'] < 650
        response = envelope(VALID, 'length' if truncated else 'stop')
        response['usage']['completion_tokens'] = min(650, body['max_tokens'])
        return httpx.Response(200, json=response)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        raw_provider = get_default_cover_identity_ocr_provider()
        raw_provider._client = client
        evidence = await extract_cover_identity(image, provider=raw_provider)
    assert len(requests) == 1
    assert requests[0]['model'] == 'synthetic-raw-model'
    if force_length:
        assert evidence.response_diagnostics.category == 'truncated_output'
        assert evidence.series_title == '' and evidence.issue_number == ''
    else:
        assert evidence.response_diagnostics.category == 'success'
        assert evidence.series_title == 'Batman' and evidence.issue_number == '253'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['openrouter', 'lmstudio'])
@pytest.mark.parametrize('data,category', [
    (envelope(VALID), 'success'),
    (envelope('  '), 'empty_output'),
    (envelope('{'+SECRET), 'malformed_json'),
    (envelope('{'+SECRET, 'length'), 'truncated_output'),
    (envelope(VALID, 'length'), 'truncated_output'),
    (envelope(json.dumps({'fields': []})), 'invalid_payload'),
    (envelope('[]'), 'invalid_payload'),
    (envelope('null'), 'invalid_payload'),
    ({'error': {'message': SECRET}}, 'provider_error'),
    ({'choices': []}, 'invalid_envelope'),
    (envelope(json.dumps({'error': SECRET})), 'provider_error'),
])
async def test_classification_without_raw_response_leakage(kind, data, category, tmp_path, caplog):
    image = tmp_path / 'synthetic.jpg'; Image.new('RGB', (20, 30)).save(image)
    seen = []
    def handler(request):
        seen.append(json.loads(request.content)); return httpx.Response(200, json=data)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await provider(kind, client).read_label_fields({'front': image})
    assert len(seen) == 1
    assert seen[0]['model'] == 'unchanged-model'
    assert seen[0]['max_tokens'] == 500 and seen[0]['temperature'] == 0
    assert result.response_diagnostics.category == category
    assert SECRET not in result.model_dump_json() and SECRET not in caplog.text
    assert not result.response_diagnostics.raw_response_retained
    if category == 'success':
        assert result.error is None and result.fields['series_title'].text == 'Batman'
    else:
        assert result.error is not None and result.fields == {} and result.raw_payload == {}
    if category == 'malformed_json':
        assert result.error == 'unparseable_json'
        assert result.response_diagnostics.response_sha256 == sha256(('{'+SECRET).encode()).hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['openrouter', 'lmstudio'])
@pytest.mark.parametrize('failure,category', [('http', 'provider_error'), ('timeout', 'timeout'), ('body', 'invalid_envelope')])
async def test_transport_and_envelope_failure_diagnostics_are_noncontent(kind, failure, category, tmp_path, caplog):
    image = tmp_path / 'synthetic.jpg'; Image.new('RGB', (20, 30)).save(image)
    def handler(request):
        if failure == 'timeout': raise httpx.ReadTimeout(SECRET, request=request)
        return httpx.Response(503 if failure == 'http' else 200, text=SECRET)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await provider(kind, client).read_label_fields({'front': image})
    assert result.response_diagnostics.category == category
    assert SECRET not in result.model_dump_json() and SECRET not in caplog.text
    if failure != 'timeout':
        assert result.response_diagnostics.fingerprint_scope == 'response_body'
        assert result.response_diagnostics.response_sha256 == sha256(SECRET.encode()).hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize('fusion', [False, True])
async def test_cover_evidence_persists_diagnostics_through_both_fusion_paths(fusion, tmp_path, monkeypatch):
    monkeypatch.setenv('INTAKE_IDENTITY_OCR_FUSION_ENABLED', '1' if fusion else '0')
    if fusion:
        import app.services.local_ocr as local_ocr
        async def local_run(*args, **kwargs):
            return SimpleNamespace(result=SimpleNamespace(regions=[]), barcode=None, engine_identity='synthetic-local', latency_ms=1)
        monkeypatch.setattr(local_ocr, 'extract_local_cover_ocr', local_run)
    image = tmp_path / 'synthetic.jpg'; Image.new('RGB', (20, 30)).save(image)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=envelope('{'+SECRET, 'length')))) as client:
        evidence = await extract_cover_identity(image, provider=provider('openrouter', client))
    restored = CoverIdentityEvidence.model_validate_json(evidence.model_dump_json())
    assert restored.response_diagnostics.category == 'truncated_output'
    assert restored.series_title == '' and restored.issue_number == ''
    assert SECRET not in restored.model_dump_json()
    if fusion: assert restored.ocr_engine == 'synthetic-local'


@pytest.mark.asyncio
async def test_match_verdict_preserves_failure_diagnostics_without_claiming_identity(tmp_path):
    image = tmp_path / 'synthetic.jpg'; Image.new('RGB', (20, 30)).save(image)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=envelope('')))) as client:
        result = await provider('openrouter', client).read_label_fields({'front': image})
    verdict = IdentityMatchVerdict.model_validate_json(_verdict_from_result(result).model_dump_json())
    assert verdict.verdict == 'uncertain'
    assert verdict.response_diagnostics.category == 'empty_output'


def test_diagnostic_schema_rejects_extra_content_unbounded_values_and_forged_types():
    for payload in [{'category': 'empty_output', 'raw_response': SECRET}, {'category': SECRET}, {'category': 'success', 'completion_tokens': 10**12}, {'category': 'success', 'response_sha256': SECRET}, {'category': 'success', 'raw_response_retained': True}, {'category': 'success', 'response_bytes': '23'}]:
        with pytest.raises(ValidationError): OCRResponseDiagnostics.model_validate(payload)
    diagnostic = classify_completion(envelope('{', SECRET), '{', None, max_tokens=500)
    assert diagnostic.category == 'malformed_json' and diagnostic.finish_reason == 'unknown'
    assert SECRET not in diagnostic.model_dump_json()


@pytest.mark.asyncio
async def test_parse_failure_usage_row_retains_cost_and_safe_failure_category(tmp_path, monkeypatch):
    import app.services.slab_ocr as transport
    rows = []
    monkeypatch.setattr(transport, 'write_openrouter_usage_row', lambda **kwargs: rows.append(kwargs))
    image = tmp_path / 'synthetic.jpg'; Image.new('RGB', (20, 30)).save(image)
    payload = envelope('{'+SECRET); payload['usage']['cost'] = .001
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload))) as client:
        result = await provider('openrouter', client).read_label_fields({'front': image})
    assert result.response_diagnostics.category == 'malformed_json'
    assert len(rows) == 1 and rows[0]['error'] == 'malformed_json'
    assert rows[0]['response_payload']['usage']['cost'] == .001
