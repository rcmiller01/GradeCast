import io
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image, ImageDraw

from app.core.config import settings
from app.models.premium import (
    SlabCertLookupEvidence,
    SlabMetadata,
    SlabMetadataSource,
    SlabService,
    ViewSlot,
)
from app.services import premium_pipeline as premium_module
from app.services.premium_pipeline import PremiumPipelineService
from app.services.slab_cert_lookup import (
    CertLookupResult,
    FixtureCGCCertLookupClient,
    InvalidCertNumber,
    cgc_cert_lookup_url,
    validate_numeric_cert,
)
from app.services.slab_intake import (
    SLAB_LABEL_FIELD_NAMES,
    SlabIntakeService,
    SlabLabelFieldDetection,
    crop_label_fields,
)
from app.services.slab_metadata import (
    merge_slab_metadata,
    parse_slab_label_identity,
    resolve_slab_metadata,
)
from app.services.slab_ocr import (
    LocalStubSlabOCRProvider,
    SlabOCRField,
    SlabOCRResult,
    slab_metadata_from_ocr,
)
from tests.private_files import needs_private


FIXTURE_ROOT = Path(__file__).parent / "fixtures"
REPO_ROOT = Path(__file__).resolve().parents[2]
SLABS_FIXTURE_IMAGE = (
    REPO_ROOT
    / "data/slabs/images/val/1121648483852_png.rf.f58b6667718872ae8af50be6be4d845b.jpg"
)
SLABS_FIXTURE_LABEL = (
    REPO_ROOT
    / "data/slabs/labels/val/1121648483852_png.rf.f58b6667718872ae8af50be6be4d845b.txt"
)


@pytest.fixture(autouse=True)
def _use_legacy_slab_intake_route(monkeypatch):
    """Keep legacy slab-intake tests independent of app .env load order."""

    monkeypatch.setenv("INTAKE_VISION_ENABLED", "0")


def _image_bytes(width: int = 1000, height: int = 1400) -> bytes:
    image = Image.new("RGB", (width, height), color=(220, 220, 220))
    draw = ImageDraw.Draw(image)
    draw.rectangle(
        (round(width * 0.10), round(height * 0.30), round(width * 0.90), round(height * 0.96)),
        fill=(30, 30, 30),
    )
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=95)
    return buffer.getvalue()


class _RaisingDetector:
    def detect(self, image_path):
        raise AssertionError("slab detector should not run when flag is off")


class _SlabDetector:
    def detect(self, image_path):
        return [
            SlabLabelFieldDetection(
                field_name="cgc_front",
                bbox_xyxy=[50, 40, 950, 260],
                confidence=0.96,
            ),
            SlabLabelFieldDetection(
                field_name="grade",
                bbox_xyxy=[60, 60, 210, 210],
                confidence=0.95,
            ),
            SlabLabelFieldDetection(
                field_name="cert_no",
                bbox_xyxy=[650, 180, 940, 250],
                confidence=0.94,
            ),
        ]


class _MixedServiceDetector:
    def detect(self, image_path):
        return [
            SlabLabelFieldDetection(
                field_name="cgc_front",
                bbox_xyxy=[50, 40, 950, 260],
                confidence=0.81,
            ),
            SlabLabelFieldDetection(
                field_name="cbcs_front",
                bbox_xyxy=[55, 42, 945, 258],
                confidence=0.93,
            ),
            SlabLabelFieldDetection(
                field_name="grade",
                bbox_xyxy=[60, 60, 210, 210],
                confidence=0.91,
            ),
            SlabLabelFieldDetection(
                field_name="cert_no",
                bbox_xyxy=[650, 180, 940, 250],
                confidence=0.90,
            ),
        ]


class _RecordingCertLookupClient:
    def __init__(self, result=None, error: Exception | None = None):
        self.result = result or CertLookupResult(cert_no="1234567890", service="cgc")
        self.error = error
        self.calls: list[str] = []

    async def lookup(self, cert_no: str):
        self.calls.append(cert_no)
        if self.error:
            raise self.error
        return self.result


def _detections_from_yolo_label(label_path: Path, *, image_size: int = 640):
    detections = []
    for line in label_path.read_text().splitlines():
        if not line.strip():
            continue
        cls_id_text, cx_text, cy_text, w_text, h_text = line.split()[:5]
        cls_id = int(cls_id_text)
        cx = float(cx_text) * image_size
        cy = float(cy_text) * image_size
        width = float(w_text) * image_size
        height = float(h_text) * image_size
        detections.append(
            SlabLabelFieldDetection(
                field_name=SLAB_LABEL_FIELD_NAMES[cls_id],
                bbox_xyxy=[
                    cx - width / 2,
                    cy - height / 2,
                    cx + width / 2,
                    cy + height / 2,
                ],
                confidence=1.0,
            )
        )
    return detections


def test_slab_metadata_label_ocr_overrides_filename_and_user_grade_mismatch():
    metadata = resolve_slab_metadata(
        label_ocr={
            "is_slabbed": True,
            "slab_service": "cgc",
            "cert_no": "1234567890",
            "label_grade": "9.8",
            "label_raw_lines": ["CGC Universal Grade", "Mark Jewelers Insert"],
        },
        filename="Action_Comics_CGC_8.0_cert_1234567890.jpg",
        user={"is_slabbed": True, "slab_grade": 9.6, "slab_service": "cgc"},
    )

    assert metadata is not None
    assert metadata.metadata_source == SlabMetadataSource.LABEL_OCR
    assert metadata.label_grade == "9.8"
    assert metadata.cert_no == "1234567890"
    assert metadata.grade_mismatch is True
    assert metadata.label_raw_lines == ["CGC Universal Grade", "Mark Jewelers Insert"]


def test_slab_metadata_filename_precedes_user_when_label_absent():
    metadata = resolve_slab_metadata(
        label_ocr=None,
        filename="Thor_CGC_7.5_cert_1234567890.jpg",
        user={"is_slabbed": True, "slab_grade": 8.0, "slab_service": "cgc"},
    )

    assert metadata is not None
    assert metadata.metadata_source == SlabMetadataSource.FILENAME
    assert metadata.label_grade == "7.5"
    assert metadata.grade_mismatch is False


@pytest.mark.asyncio
@needs_private("data/slabs/labels/val/1121648483852_png.rf.f58b6667718872ae8af50be6be4d845b.txt")
async def test_local_slab_ocr_fixture_crops_convert_to_metadata(tmp_path):
    crop_dir = FIXTURE_ROOT / "slab_ocr"
    crop_paths = crop_label_fields(
        image_path=SLABS_FIXTURE_IMAGE,
        detections=_detections_from_yolo_label(SLABS_FIXTURE_LABEL),
        output_dir=tmp_path / "slab_fixture_crops",
    )
    provider = LocalStubSlabOCRProvider(fixture_path=crop_dir / "ocr_result.json")

    result = await provider.read_label_fields(crop_paths)
    metadata = slab_metadata_from_ocr(result, crop_paths=crop_paths)

    assert Path(crop_paths["grade"]).exists()
    assert result.model == "local_stub_fixture"
    assert metadata is not None
    assert metadata.cert_no == "1234567890"
    assert metadata.label_grade == "9.8"
    assert metadata.label_page_quality == "White Pages"
    assert metadata.label_variant_notes == ["Mark Jewelers Insert"]
    assert metadata.label_crop_paths["grade"].endswith("grade.jpg")


def test_cert_no_field_rejects_implausible_issue_number(tmp_path):
    """WO-2026-07-10-G live e2e finding: with no cert_no visible on an
    older-style CGC label, the model filled fields.cert_no with the issue
    number ("168") instead. That must never become authoritative slab
    metadata -- a fabricated cert is worse than a missing one."""
    result = SlabOCRResult(
        fields={"cert_no": SlabOCRField(text="168", confidence=0.9)},
        raw_lines=["Action Comics #168"],
        model="test_stub",
    )

    metadata = slab_metadata_from_ocr(result)

    assert metadata is not None
    assert metadata.cert_no is None
    assert metadata.rejected_cert_candidates == ["168"]


def test_cert_no_field_accepts_plausible_long_value():
    result = SlabOCRResult(
        fields={"cert_no": SlabOCRField(text="1234567890", confidence=0.98)},
        raw_lines=["CGC Universal Grade"],
        model="test_stub",
    )

    metadata = slab_metadata_from_ocr(result)

    assert metadata is not None
    assert metadata.cert_no == "1234567890"
    assert metadata.rejected_cert_candidates == []


def test_extract_cert_no_fallback_rejects_implausible_value():
    """The free-text fallback (_extract_cert_no) gets the same plausibility
    check as the structured fields.cert_no path: a matched candidate with
    fewer than 7 digits after stripping punctuation is rejected too."""
    result = SlabOCRResult(
        fields={},
        raw_lines=["Cert # 12-3456"],
        model="test_stub",
    )

    metadata = slab_metadata_from_ocr(result)

    assert metadata is not None
    assert metadata.cert_no is None
    assert metadata.rejected_cert_candidates == ["123456"]


def test_extract_cert_no_fallback_accepts_plausible_value():
    result = SlabOCRResult(
        fields={},
        raw_lines=["Cert # 1234567890"],
        model="test_stub",
    )

    metadata = slab_metadata_from_ocr(result)

    assert metadata is not None
    assert metadata.cert_no == "1234567890"
    assert metadata.rejected_cert_candidates == []


def test_missing_cert_never_backfilled_from_issue_text():
    """A rejected cert_no field candidate must not fall through to a
    fabricated fallback -- the fallback still runs, but only accepts its
    own independently-plausible candidate (there is none here)."""
    result = SlabOCRResult(
        fields={"cert_no": SlabOCRField(text="168", confidence=0.9)},
        raw_lines=["Action Comics #168", "9.8 White Pages"],
        model="test_stub",
    )

    metadata = slab_metadata_from_ocr(result)

    assert metadata is not None
    assert metadata.cert_no is None


def test_parse_slab_label_identity_title_and_publisher_lines():
    parsed = parse_slab_label_identity(
        ["CGC Universal Grade", "Action Comics #168", "DC Comics, 5/52"]
    )

    assert parsed["series_name"] == "Action Comics"
    assert parsed["issue_number"] == "168"
    assert parsed["publisher"] == "DC Comics"
    assert parsed["year"] == 1952


def test_parse_slab_label_identity_no_signal_returns_empty():
    parsed = parse_slab_label_identity(
        ["CGC Universal Grade", "9.8 White Pages", "Certification No. 1234567890"]
    )

    assert parsed == {}


@pytest.mark.asyncio
async def test_upload_view_wires_slab_label_identity_and_d3_validation(monkeypatch, tmp_path):
    """End-to-end through upload_view(): slab label OCR identity feeds the
    GCD hook, which unblocks D3's clean-cover validation for a slab
    session -- neither ran before this WO (session identity stayed null
    for slabs)."""
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)

    monkeypatch.setattr(
        premium_module,
        "validate_identity_against_reference",
        AsyncMock(
            return_value=premium_module.IdentityMatchVerdict(
                verdict="same_issue", confidence=0.93, model="test_stub",
            )
        ),
    )

    from app.services.reference_catalog import GCDIdentityMatch

    catalog = MagicMock()
    catalog.is_available.return_value = True
    catalog.confirm_identity.return_value = GCDIdentityMatch(
        submitted_title="Action Comics",
        submitted_issue="168",
        verification_state="gcd_confirmed",
        gcd_issue_id=42,
        gcd_series_id=7,
        gcd_title="Action Comics",
        gcd_issue_number="168",
        gcd_publisher="DC Comics",
        gcd_year=1952,
        name_similarity=0.98,
    )
    catalog.list_stored_variants.return_value = []
    catalog.build_coverbrowser_candidates.return_value = ["candidate-1"]
    catalog.fetch_and_store_next_variant = AsyncMock(return_value=("1", "/tmp/slab_ref_front.jpg"))

    ocr_provider = LocalStubSlabOCRProvider(
        result=SlabOCRResult(
            fields={
                "cert_no": SlabOCRField(text="168", confidence=0.5),
                "grade": SlabOCRField(text="9.8", confidence=0.99),
            },
            raw_lines=[
                "CGC Universal Grade",
                "9.8 White Pages",
                "Action Comics #168",
                "DC Comics, 5/52",
            ],
            model="test_stub",
        )
    )
    comic_id = "slab-identity-e2e"
    premium_module._sessions.pop(comic_id, None)
    service = PremiumPipelineService(reference_catalog=catalog)
    service.slab_intake = SlabIntakeService(
        detector=_SlabDetector(),
        ocr_provider=ocr_provider,
    )

    status = await service.upload_view(
        comic_id=comic_id,
        view=ViewSlot.FRONT_FLAT,
        file_bytes=_image_bytes(),
        filename="slab_front.jpg",
    )

    session = premium_module._sessions[comic_id]
    assert status.uploaded is True
    # Cert plausibility hygiene held even inside the full upload flow.
    assert status.slab_metadata.cert_no is None
    assert status.slab_metadata.rejected_cert_candidates == ["168"]
    # Label OCR identity wiring populated session identity.
    assert session["identity"]["series_name"] == "Action Comics"
    assert session["identity"]["issue_number"] == "168"
    assert session["identity"]["source"] == "label_ocr"
    # GCD hook ran for the slab session.
    catalog.confirm_identity.assert_called_once()
    # D3 clean-cover validation ran too -- previously blocked by null identity.
    assert session["identity"]["verification_state"] == "visual_confirmed"
    assert session["matched_reference"]["gcd_issue_id"] == 42
    assert Path(
        premium_module.validate_identity_against_reference.await_args.kwargs["front_path"]
    ).name == "front_flat_book_window_native.jpg"


@pytest.mark.asyncio
async def test_upload_view_blocks_slab_grading_when_book_window_is_unresolved(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    comic_id = "slab-book-window-unresolved"
    premium_module._sessions.pop(comic_id, None)
    service = PremiumPipelineService()
    service.slab_intake = SlabIntakeService(
        detector=_SlabDetector(),
        ocr_provider=LocalStubSlabOCRProvider(),
    )
    buffer = io.BytesIO()
    Image.new("RGB", (1000, 1400), color=(220, 220, 220)).save(buffer, format="JPEG")

    status = await service.upload_view(
        comic_id=comic_id,
        view=ViewSlot.FRONT_FLAT,
        file_bytes=buffer.getvalue(),
        filename="slab_front.jpg",
    )

    session = premium_module._sessions[comic_id]
    view_data = session["views"][ViewSlot.FRONT_FLAT.value]
    assert status.uploaded is True
    assert status.grading_ready is False
    assert status.slab_book_window is not None
    assert status.slab_book_window.state == "unavailable"
    assert view_data["book_window_grading_blocked"] is True
    assert any("Slab book-window crop unavailable" in error for error in status.validation_errors)


def test_cgc_cert_validation_rejects_non_numeric_before_lookup():
    assert validate_numeric_cert(" 1234567890 ") == "1234567890"
    assert cgc_cert_lookup_url("1234567890").endswith("/1234567890/")
    with pytest.raises(InvalidCertNumber):
        validate_numeric_cert("12345abc")


@pytest.mark.asyncio
async def test_cgc_cert_lookup_uses_recorded_fixture_only():
    client = FixtureCGCCertLookupClient(
        {"1234567890": FIXTURE_ROOT / "cgc_cert" / "1234567890.html"}
    )

    result = await client.lookup("1234567890")

    assert result.cert_no == "1234567890"
    assert result.title == "Action Comics"
    assert result.issue_no == "252"
    assert result.grade == "9.8"
    assert result.page_quality == "White"


@pytest.mark.asyncio
async def test_slab_intake_cert_lookup_valid_cgc_cert_called_once_and_stored(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("SLAB_CERT_LOOKUP_ENABLED", "1")
    image_path = tmp_path / "slab.jpg"
    image_path.write_bytes(_image_bytes())
    lookup_client = _RecordingCertLookupClient(
        CertLookupResult(
            cert_no="1234567890",
            service="cgc",
            title="Action Comics",
            issue_no="252",
            publisher="DC Comics",
            issue_date="May 1959",
            grade="9.8",
            page_quality="White",
            restoration="Universal",
            raw={"text": "Title\nAction Comics\nIssue\n252"},
        )
    )
    service = SlabIntakeService(
        detector=_SlabDetector(),
        ocr_provider=LocalStubSlabOCRProvider(
            result=SlabOCRResult(
                fields={
                    "cert_no": SlabOCRField(text="1234567890", confidence=0.99),
                    "grade": SlabOCRField(text="9.8", confidence=0.99),
                },
                raw_lines=["CGC Universal Grade"],
                model="test_stub",
            )
        ),
        cert_lookup_client=lookup_client,
    )

    metadata = await service.process_view(
        image_path=image_path,
        output_dir=tmp_path / "crops",
        filename="slab_front.jpg",
    )

    assert lookup_client.calls == ["1234567890"]
    assert metadata.cert_lookup.status == "success"
    assert metadata.cert_lookup.title == "Action Comics"
    assert metadata.cert_lookup.page_quality == "White"
    assert metadata.cert_lookup.summary_text.startswith("Title")
    assert metadata.cert_lookup_mismatches == []


@pytest.mark.asyncio
async def test_slab_intake_cert_lookup_disabled_does_not_call_client(
    monkeypatch,
    tmp_path,
):
    monkeypatch.delenv("SLAB_CERT_LOOKUP_ENABLED", raising=False)
    monkeypatch.setattr(settings, "SLAB_CERT_LOOKUP_ENABLED", False, raising=False)
    lookup_client = _RecordingCertLookupClient(error=AssertionError("should not call lookup"))
    service = SlabIntakeService(
        detector=_SlabDetector(),
        ocr_provider=LocalStubSlabOCRProvider(),
        cert_lookup_client=lookup_client,
    )
    metadata = SlabMetadata(
        is_slabbed=True,
        slab_service=SlabService.CGC,
        cert_no="1234567890",
        label_grade="9.8",
        label_page_quality="White",
        label_raw_lines=["CGC Universal Grade"],
        label_crop_paths={"cert_no": str(tmp_path / "cert_no.jpg")},
        rejected_cert_candidates=["168"],
        metadata_source=SlabMetadataSource.LABEL_OCR,
    )
    before = metadata.model_dump(mode="json")

    after = await service._maybe_apply_cert_lookup(metadata)

    assert after.model_dump(mode="json") == before
    assert lookup_client.calls == []


@pytest.mark.asyncio
async def test_slab_intake_cert_lookup_missing_or_rejected_cert_does_not_call_client(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("SLAB_CERT_LOOKUP_ENABLED", "1")
    image_path = tmp_path / "slab.jpg"
    image_path.write_bytes(_image_bytes())
    lookup_client = _RecordingCertLookupClient(error=AssertionError("should not call lookup"))
    service = SlabIntakeService(
        detector=_SlabDetector(),
        ocr_provider=LocalStubSlabOCRProvider(
            result=SlabOCRResult(
                fields={"cert_no": SlabOCRField(text="168", confidence=0.9)},
                raw_lines=["Action Comics #168"],
                model="test_stub",
            )
        ),
        cert_lookup_client=lookup_client,
    )

    metadata = await service.process_view(
        image_path=image_path,
        output_dir=tmp_path / "crops",
        filename="slab_front.jpg",
    )

    assert lookup_client.calls == []
    assert metadata.cert_no is None
    assert metadata.rejected_cert_candidates == ["168"]
    assert metadata.cert_lookup.status == "skipped_no_valid_cert"


def test_merge_slab_metadata_preserves_successful_cert_lookup_over_later_error():
    success = SlabMetadata(
        is_slabbed=True,
        slab_service=SlabService.CGC,
        cert_no="1234567890",
        cert_lookup=SlabCertLookupEvidence(
            status="success",
            cert_no="1234567890",
            service="cgc",
            title="Action Comics",
            issue_no="168",
        ),
        cert_lookup_mismatches=["grade: label_ocr='9.6' cert_lookup='9.8'"],
        metadata_source=SlabMetadataSource.LABEL_OCR,
    )
    later_error = SlabMetadata(
        is_slabbed=True,
        slab_service=SlabService.CGC,
        cert_no="1234567890",
        cert_lookup=SlabCertLookupEvidence(
            status="error",
            cert_no="1234567890",
            service="cgc",
            error="fixture miss",
        ),
        cert_lookup_mismatches=["publisher: label_ocr='DC' cert_lookup='National'"],
        metadata_source=SlabMetadataSource.LABEL_OCR,
    )

    merged = merge_slab_metadata(success, later_error)

    assert merged.cert_lookup.status == "success"
    assert merged.cert_lookup.title == "Action Comics"
    assert merged.cert_lookup.error is None
    assert merged.cert_lookup_mismatches == [
        "grade: label_ocr='9.6' cert_lookup='9.8'",
        "publisher: label_ocr='DC' cert_lookup='National'",
    ]

    recovered = merge_slab_metadata(later_error, success)
    assert recovered.cert_lookup.status == "success"
    assert recovered.cert_lookup.title == "Action Comics"
    assert recovered.cert_lookup_mismatches == [
        "publisher: label_ocr='DC' cert_lookup='National'",
        "grade: label_ocr='9.6' cert_lookup='9.8'",
    ]


@pytest.mark.asyncio
async def test_slab_intake_cert_lookup_non_cgc_service_does_not_call_client(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("SLAB_CERT_LOOKUP_ENABLED", "1")
    image_path = tmp_path / "slab.jpg"
    image_path.write_bytes(_image_bytes())
    lookup_client = _RecordingCertLookupClient(error=AssertionError("should not call lookup"))
    service = SlabIntakeService(
        detector=_MixedServiceDetector(),
        ocr_provider=LocalStubSlabOCRProvider(
            result=SlabOCRResult(
                fields={"cert_no": SlabOCRField(text="1234567890", confidence=0.99)},
                raw_lines=["CBCS Verified"],
                model="test_stub",
            )
        ),
        cert_lookup_client=lookup_client,
    )

    metadata = await service.process_view(
        image_path=image_path,
        output_dir=tmp_path / "crops",
        filename="cbcs_front.jpg",
    )

    assert metadata.slab_service == "cbcs"
    assert lookup_client.calls == []
    assert metadata.cert_lookup.status == "skipped_non_cgc"


@pytest.mark.asyncio
async def test_cert_lookup_fills_missing_page_quality_but_not_conflicting_ocr(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("SLAB_CERT_LOOKUP_ENABLED", "1")
    image_path = tmp_path / "slab.jpg"
    image_path.write_bytes(_image_bytes())

    missing_client = _RecordingCertLookupClient(
        CertLookupResult(
            cert_no="1234567890",
            service="cgc",
            page_quality="White",
        )
    )
    missing_service = SlabIntakeService(
        detector=_SlabDetector(),
        ocr_provider=LocalStubSlabOCRProvider(
            result=SlabOCRResult(
                fields={"cert_no": SlabOCRField(text="1234567890", confidence=0.99)},
                raw_lines=["CGC Universal Grade"],
                model="test_stub",
            )
        ),
        cert_lookup_client=missing_client,
    )
    filled = await missing_service.process_view(
        image_path=image_path,
        output_dir=tmp_path / "missing_crops",
        filename="slab_front.jpg",
    )

    assert filled.label_page_quality == "White"
    assert filled.cert_lookup.filled_fields == ["label_page_quality"]

    conflict_client = _RecordingCertLookupClient(
        CertLookupResult(
            cert_no="1234567890",
            service="cgc",
            page_quality="White",
        )
    )
    conflict_service = SlabIntakeService(
        detector=_SlabDetector(),
        ocr_provider=LocalStubSlabOCRProvider(
            result=SlabOCRResult(
                fields={
                    "cert_no": SlabOCRField(text="1234567890", confidence=0.99),
                    "page_quality": SlabOCRField(text="Off-White", confidence=0.99),
                },
                raw_lines=["CGC Universal Grade", "Off-White Pages"],
                model="test_stub",
            )
        ),
        cert_lookup_client=conflict_client,
    )
    conflicted = await conflict_service.process_view(
        image_path=image_path,
        output_dir=tmp_path / "conflict_crops",
        filename="slab_front.jpg",
    )

    assert conflicted.label_page_quality == "Off-White"
    assert conflicted.cert_lookup.filled_fields == []
    assert any("page_quality" in item for item in conflicted.cert_lookup_mismatches)


@pytest.mark.asyncio
async def test_cert_lookup_grade_title_issue_mismatches_are_recorded(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("SLAB_CERT_LOOKUP_ENABLED", "1")
    image_path = tmp_path / "slab.jpg"
    image_path.write_bytes(_image_bytes())
    lookup_client = _RecordingCertLookupClient(
        CertLookupResult(
            cert_no="1234567890",
            service="cgc",
            title="Detective Comics",
            issue_no="27",
            publisher="DC Comics",
            issue_date="May 1939",
            grade="9.8",
        )
    )
    service = SlabIntakeService(
        detector=_SlabDetector(),
        ocr_provider=LocalStubSlabOCRProvider(
            result=SlabOCRResult(
                fields={
                    "cert_no": SlabOCRField(text="1234567890", confidence=0.99),
                    "grade": SlabOCRField(text="9.6", confidence=0.99),
                },
                raw_lines=["Action Comics #168", "DC Comics, 5/52"],
                model="test_stub",
            )
        ),
        cert_lookup_client=lookup_client,
    )

    metadata = await service.process_view(
        image_path=image_path,
        output_dir=tmp_path / "crops",
        filename="slab_front.jpg",
    )

    assert metadata.label_grade == "9.6"
    assert any("grade" in item for item in metadata.cert_lookup_mismatches)
    assert any("title" in item for item in metadata.cert_lookup_mismatches)
    assert any("issue_no" in item for item in metadata.cert_lookup_mismatches)
    assert any("issue_date" in item for item in metadata.cert_lookup_mismatches)


@pytest.mark.asyncio
async def test_cert_lookup_identity_fills_session_and_triggers_validation(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("SLAB_CERT_LOOKUP_ENABLED", "1")
    monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(
        premium_module,
        "validate_identity_against_reference",
        AsyncMock(
            return_value=premium_module.IdentityMatchVerdict(
                verdict="same_issue", confidence=0.95, model="test_stub",
            )
        ),
    )

    from app.services.reference_catalog import GCDIdentityMatch

    catalog = MagicMock()
    catalog.is_available.return_value = True
    catalog.confirm_identity.return_value = GCDIdentityMatch(
        submitted_title="Action Comics",
        submitted_issue="168",
        submitted_publisher="DC Comics",
        submitted_year=1952,
        verification_state="gcd_confirmed",
        gcd_issue_id=42,
        gcd_series_id=7,
        gcd_title="Action Comics",
        gcd_issue_number="168",
        gcd_publisher="DC Comics",
        gcd_year=1952,
        name_similarity=0.98,
    )
    catalog.list_stored_variants.return_value = []
    catalog.build_coverbrowser_candidates.return_value = ["candidate-1"]
    catalog.fetch_and_store_next_variant = AsyncMock(return_value=("1", "/tmp/slab_ref_front.jpg"))

    comic_id = "slab-cert-lookup-identity"
    premium_module._sessions.pop(comic_id, None)
    service = PremiumPipelineService(reference_catalog=catalog)
    service.slab_intake = SlabIntakeService(
        detector=_SlabDetector(),
        ocr_provider=LocalStubSlabOCRProvider(
            result=SlabOCRResult(
                fields={"cert_no": SlabOCRField(text="1234567890", confidence=0.99)},
                raw_lines=["CGC Universal Grade"],
                model="test_stub",
            )
        ),
        cert_lookup_client=_RecordingCertLookupClient(
            CertLookupResult(
                cert_no="1234567890",
                service="cgc",
                title="Action Comics",
                issue_no="168",
                publisher="DC Comics",
                issue_date="May 1952",
            )
        ),
    )

    status = await service.upload_view(
        comic_id=comic_id,
        view=ViewSlot.FRONT_FLAT,
        file_bytes=_image_bytes(),
        filename="slab_front.jpg",
    )

    session = premium_module._sessions[comic_id]
    assert status.uploaded is True
    assert session["identity"]["series_name"] == "Action Comics"
    assert session["identity"]["issue_number"] == "168"
    assert session["identity"]["source"] == "cert_lookup"
    catalog.confirm_identity.assert_called_once()
    assert session["identity"]["verification_state"] == "visual_confirmed"
    assert session["matched_reference"]["gcd_issue_id"] == 42


@pytest.mark.asyncio
async def test_cert_lookup_corrob_identity_still_triggers_validation_without_overwrite(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("SLAB_CERT_LOOKUP_ENABLED", "1")
    monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    validate_mock = AsyncMock(
        return_value=premium_module.IdentityMatchVerdict(
            verdict="same_issue", confidence=0.95, model="test_stub",
        )
    )
    monkeypatch.setattr(premium_module, "validate_identity_against_reference", validate_mock)

    from app.services.reference_catalog import GCDIdentityMatch

    catalog = MagicMock()
    catalog.is_available.return_value = True
    catalog.confirm_identity.return_value = GCDIdentityMatch(
        submitted_title="Action Comics",
        submitted_issue="168",
        submitted_publisher="DC Comics",
        submitted_year=1952,
        verification_state="gcd_confirmed",
        gcd_issue_id=42,
        gcd_series_id=7,
        gcd_title="Action Comics",
        gcd_issue_number="168",
        gcd_publisher="DC Comics",
        gcd_year=1952,
        name_similarity=0.98,
    )
    catalog.list_stored_variants.return_value = []
    catalog.build_coverbrowser_candidates.return_value = ["candidate-1"]
    catalog.fetch_and_store_next_variant = AsyncMock(return_value=("1", "/tmp/slab_ref_front.jpg"))

    comic_id = "slab-cert-lookup-corroborates"
    premium_module._sessions.pop(comic_id, None)
    service = PremiumPipelineService(reference_catalog=catalog)
    session = service.get_or_create_session(comic_id)
    session["identity"] = {
        "series_name": "Action Comics",
        "issue_number": "168",
        "publisher": "DC Comics",
        "year": 1952,
        "source": "label_ocr",
    }
    service.slab_intake = SlabIntakeService(
        detector=_SlabDetector(),
        ocr_provider=LocalStubSlabOCRProvider(
            result=SlabOCRResult(
                fields={"cert_no": SlabOCRField(text="1234567890", confidence=0.99)},
                raw_lines=["CGC Universal Grade"],
                model="test_stub",
            )
        ),
        cert_lookup_client=_RecordingCertLookupClient(
            CertLookupResult(
                cert_no="1234567890",
                service="cgc",
                title="Action Comics",
                issue_no="168",
                publisher="National Periodical Publications",
                issue_date="May 1952",
            )
        ),
    )

    status = await service.upload_view(
        comic_id=comic_id,
        view=ViewSlot.FRONT_FLAT,
        file_bytes=_image_bytes(),
        filename="slab_front.jpg",
    )

    session = premium_module._sessions[comic_id]
    assert status.uploaded is True
    assert session["identity"]["series_name"] == "Action Comics"
    assert session["identity"]["issue_number"] == "168"
    assert session["identity"]["publisher"] == "DC Comics"
    assert session["identity"]["source"] == "label_ocr"
    assert any(
        "identity.publisher" in mismatch
        and "National Periodical Publications" in mismatch
        for mismatch in session["slab_metadata"]["cert_lookup_mismatches"]
    )
    catalog.confirm_identity.assert_called_once()
    assert catalog.confirm_identity.call_args.kwargs["publisher"] == "DC Comics"
    validate_mock.assert_awaited_once()
    assert session["identity"]["verification_state"] == "visual_confirmed"
    assert session["matched_reference"]["gcd_issue_id"] == 42


@pytest.mark.asyncio
async def test_cert_lookup_fixture_miss_records_error_without_upload_failure(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("SLAB_CERT_LOOKUP_ENABLED", "1")
    image_path = tmp_path / "slab.jpg"
    image_path.write_bytes(_image_bytes())
    service = SlabIntakeService(
        detector=_SlabDetector(),
        ocr_provider=LocalStubSlabOCRProvider(
            result=SlabOCRResult(
                fields={"cert_no": SlabOCRField(text="1234567890", confidence=0.99)},
                raw_lines=["CGC Universal Grade"],
                model="test_stub",
            )
        ),
        cert_lookup_client=FixtureCGCCertLookupClient({}),
    )

    metadata = await service.process_view(
        image_path=image_path,
        output_dir=tmp_path / "crops",
        filename="slab_front.jpg",
    )

    assert metadata.cert_no == "1234567890"
    assert metadata.cert_lookup.status == "error"
    assert "KeyError" in metadata.cert_lookup.error


@pytest.mark.asyncio
async def test_slab_service_uses_top_confidence_service_class(tmp_path):
    image_path = tmp_path / "mixed-service.jpg"
    Image.new("RGB", (1000, 1400), color=(220, 220, 220)).save(image_path)
    service = SlabIntakeService(
        detector=_MixedServiceDetector(),
        ocr_provider=LocalStubSlabOCRProvider(),
    )

    metadata = await service.process_view(
        image_path=image_path,
        output_dir=tmp_path / "crops",
        filename="mixed_service_label.jpg",
    )

    assert metadata is not None
    assert metadata.is_slabbed is True
    assert metadata.slab_service == "cbcs"
    assert "cbcs_front" in metadata.label_crop_paths


@pytest.mark.asyncio
async def test_upload_view_flag_off_does_not_run_slab_intake(monkeypatch, tmp_path):
    monkeypatch.delenv("SLAB_INTAKE_ENABLED", raising=False)
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    comic_id = "slab-flag-off"
    premium_module._sessions.pop(comic_id, None)
    service = PremiumPipelineService()
    service.slab_intake = SlabIntakeService(
        detector=_RaisingDetector(),
        ocr_provider=LocalStubSlabOCRProvider(),
    )

    status = await service.upload_view(
        comic_id=comic_id,
        view=ViewSlot.FRONT_FLAT,
        file_bytes=_image_bytes(),
        filename="Action_Comics_CGC_9.8_cert_1234567890.jpg",
    )

    session = premium_module._sessions[comic_id]
    assert status.uploaded is True
    assert status.slab_metadata is None
    assert "slab_metadata" not in session


@pytest.mark.asyncio
async def test_upload_view_flag_on_populates_slab_metadata_and_crop_paths(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    comic_id = "slab-flag-on"
    premium_module._sessions.pop(comic_id, None)
    provider = LocalStubSlabOCRProvider(
        fixture_path=FIXTURE_ROOT / "slab_ocr" / "ocr_result.json"
    )
    service = PremiumPipelineService()
    service.slab_intake = SlabIntakeService(
        detector=_SlabDetector(),
        ocr_provider=provider,
    )

    status = await service.upload_view(
        comic_id=comic_id,
        view=ViewSlot.FRONT_FLAT,
        file_bytes=_image_bytes(),
        filename="Action_Comics_CGC_8.0_cert_1234567890.jpg",
    )

    metadata = status.slab_metadata
    assert metadata is not None
    assert metadata.is_slabbed is True
    assert metadata.slab_service == "cgc"
    assert metadata.label_grade == "9.8"
    assert metadata.grade_mismatch is True
    assert set(metadata.label_crop_paths) >= {"cgc_front", "grade", "cert_no"}
    assert all(Path(path).exists() for path in metadata.label_crop_paths.values())
