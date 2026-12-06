import XCTest
import ImageIO
import UniformTypeIdentifiers
@testable import SuppliedPhotoCore

final class CaptureSessionTests: XCTestCase {
    var root: URL!
    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }
    override func tearDownWithError() throws { try FileManager.default.removeItem(at: root) }

    func plan(required: [String] = ["alpha", "beta"]) throws -> ServedPlan {
        let slots: [[String: Any]] = ["alpha", "beta", "optional"].enumerated().map { index, id in
            ["id": id, "archetype": "flat", "order": index + 1,
             "required_for_capture": required.contains(id), "required_for_finalization": required.contains(id),
             "guide": ["key": "guide.\(id)", "title": "Served \(id)", "body": "Keep every edge visible."]]
        }
        return try JSONDecoder().decode(ServedPlan.self, from: JSONSerialization.data(withJSONObject: [
            "name": "test_dynamic_plan", "version": 7, "capture_api_enabled": true,
            "capture_submission_required_slots": required, "slots": slots]))
    }

    func image(_ value: CGFloat = 0.2, orientation: Int = 1, type: UTType = .jpeg) throws -> URL {
        let context = try XCTUnwrap(CGContext(data: nil, width: 8, height: 4, bitsPerComponent: 8,
            bytesPerRow: 32, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
        context.setFillColor(CGColor(red: value, green: 0.3, blue: 0.5, alpha: 1))
        context.fill(CGRect(x: 0, y: 0, width: 8, height: 4))
        let data = NSMutableData()
        let destination = try XCTUnwrap(CGImageDestinationCreateWithData(data, type.identifier as CFString, 1, nil))
        CGImageDestinationAddImage(destination, try XCTUnwrap(context.makeImage()), [kCGImagePropertyOrientation: orientation] as CFDictionary)
        XCTAssertTrue(CGImageDestinationFinalize(destination))
        let url = root.appendingPathComponent(UUID().uuidString)
        try (data as Data).write(to: url)
        return url
    }

    func session() throws -> CaptureSession { try CaptureSession(directory: root.appendingPathComponent("scan"), plan: plan()) }
    func review(_ session: CaptureSession, slot: String, value: CGFloat) throws -> OriginalPhoto {
        let request = try session.beginSelection(for: slot)
        let photo = try session.originals.importProviderFile(image(value))
        try session.receive(photo, for: request)
        return photo
    }

    func testProviderBytesOrientationAndUnknownCaptureTimeSurviveRestart() throws {
        let session = try session()
        let request = try session.beginSelection(for: "alpha")
        let source = try image(orientation: 6)
        let bytes = try Data(contentsOf: source)
        let selected = Date(timeIntervalSince1970: 10)
        let photo = try session.originals.importProviderFile(source, selectedAt: selected)
        XCTAssertEqual(photo.exifOrientation, 6)
        XCTAssertEqual(photo.width, 8)
        XCTAssertEqual(photo.height, 4)
        XCTAssertEqual(photo.captureSource, "ios_photo_library")
        XCTAssertNil(photo.capturedAt)
        XCTAssertEqual(photo.selectedAt, selected)
        XCTAssertEqual(photo.sha256, OriginalStore.hash(bytes))
        try session.receive(photo, for: request)
        try session.accept(slotID: "alpha")
        try FileManager.default.removeItem(at: source) // Provider access disappears.
        let reopened = try CaptureSession(directory: root.appendingPathComponent("scan"))
        XCTAssertEqual(reopened.snapshot.scanID, session.snapshot.scanID)
        XCTAssertEqual(reopened.snapshot.photos["alpha"]?.accepted, photo)
        XCTAssertEqual(try Data(contentsOf: reopened.originals.url(for: photo)), bytes)
    }

    func testCancellationAfterRestartPreservesAcceptedAndReviewPhotos() throws {
        let session = try session()
        let accepted = try review(session, slot: "alpha", value: 0.2)
        try session.accept(slotID: "alpha")
        let draft = try review(session, slot: "alpha", value: 0.7)
        let request = try session.beginSelection(for: "alpha")
        let reopened = try CaptureSession(directory: root.appendingPathComponent("scan"))
        try reopened.cancelSelection(request)
        XCTAssertEqual(reopened.snapshot.photos["alpha"]?.accepted, accepted)
        XCTAssertEqual(reopened.snapshot.photos["alpha"]?.review, draft)
        try reopened.originals.verify(accepted)
        try reopened.originals.verify(draft)
    }

    func testRetakeRetainsRejectedOriginalProvenanceAndDoesNotChangeScan() throws {
        let session = try session()
        let accepted = try review(session, slot: "alpha", value: 0.2)
        try session.accept(slotID: "alpha")
        let reviewPhoto = try review(session, slot: "beta", value: 0.8)
        let identity = session.snapshot.scanID
        try session.retake(slotID: "beta")
        XCTAssertNil(session.snapshot.photos["beta"]?.review)
        try session.originals.verify(reviewPhoto)
        XCTAssertEqual(session.snapshot.retainedAttempts.last?.photo, reviewPhoto)
        XCTAssertEqual(session.snapshot.retainedAttempts.last?.reason, "retake")
        XCTAssertEqual(session.snapshot.retainedAttempts.last?.slotID, "beta")
        try session.originals.verify(accepted)
        XCTAssertEqual(session.snapshot.scanID, identity)
        XCTAssertEqual(try CaptureSession(directory: root.appendingPathComponent("scan")).snapshot, session.snapshot)
    }

    func testRequirednessAndProgressionComeFromServedPlan() throws {
        let session = try CaptureSession(directory: root.appendingPathComponent("scan"), plan: plan(required: ["beta"]))
        _ = try review(session, slot: "beta", value: 0.2)
        XCTAssertFalse(session.snapshot.readyForSubmissionIntegration)
        try session.accept(slotID: "beta")
        XCTAssertTrue(session.snapshot.readyForSubmissionIntegration)
        XCTAssertNil(session.snapshot.photos["alpha"]?.accepted)
        let other = try self.sessionForOtherDirectory()
        _ = try review(other, slot: "alpha", value: 0.3)
        try other.accept(slotID: "alpha")
        XCTAssertEqual(other.snapshot.selectedSlotID, "beta")
        XCTAssertFalse(other.snapshot.readyForSubmissionIntegration)
    }

    private func sessionForOtherDirectory() throws -> CaptureSession {
        try CaptureSession(directory: root.appendingPathComponent("other"), plan: plan())
    }

    func testWrongSlotAndDelayedProviderResultCannotReassign() throws {
        let session = try session()
        XCTAssertThrowsError(try session.beginSelection(for: "unknown"))
        let request = try session.beginSelection(for: "alpha")
        try session.selectSlot("beta")
        let photo = try session.originals.importProviderFile(image())
        XCTAssertThrowsError(try session.receive(photo, for: request)) { XCTAssertEqual($0 as? CaptureError, .staleSelection) }
        XCTAssertTrue(session.snapshot.photos.values.allSatisfy { $0.accepted == nil && $0.review == nil })
        try session.originals.verify(photo) // Ambiguous orphan is retained.
    }

    func testSameImageCannotFillAnotherRequiredView() throws {
        let session = try session()
        let photo = try review(session, slot: "alpha", value: 0.2)
        try session.accept(slotID: "alpha")
        let request = try session.beginSelection(for: "beta")
        let duplicate = try session.originals.importProviderFile(session.originals.url(for: photo))
        XCTAssertThrowsError(try session.receive(duplicate, for: request)) { XCTAssertEqual($0 as? CaptureError, .duplicateImage) }
        XCTAssertNil(session.snapshot.photos["beta"]?.review)
        try session.originals.verify(photo)
    }

    func testUnsupportedAndMalformedFilesDoNotAffectExistingAcceptedPhoto() throws {
        let session = try session()
        let accepted = try review(session, slot: "alpha", value: 0.2)
        try session.accept(slotID: "alpha")
        let png = try image(type: .png)
        XCTAssertThrowsError(try session.originals.importProviderFile(png)) { XCTAssertEqual($0 as? CaptureError, .unsupportedImage) }
        let invalid = root.appendingPathComponent("fake.jpg")
        try Data("not a JPEG".utf8).write(to: invalid)
        XCTAssertThrowsError(try session.originals.importProviderFile(invalid))
        try session.originals.verify(accepted)
        XCTAssertTrue(FileManager.default.fileExists(atPath: png.path))
    }

    func testTamperedFileBlocksAcceptanceAndRestartWithoutDeletingEvidence() throws {
        let session = try session()
        let photo = try review(session, slot: "alpha", value: 0.2)
        let before = session.snapshot
        try Data("changed".utf8).write(to: session.originals.url(for: photo))
        XCTAssertThrowsError(try session.accept(slotID: "alpha")) { XCTAssertEqual($0 as? CaptureError, .integrityMismatch) }
        XCTAssertEqual(session.snapshot, before)
        XCTAssertThrowsError(try CaptureSession(directory: root.appendingPathComponent("scan")))
        XCTAssertTrue(FileManager.default.fileExists(atPath: session.originals.url(for: photo).path))
    }

    func testAChangedPlanCannotReplacePersistedContract() throws {
        _ = try session()
        XCTAssertThrowsError(try CaptureSession(directory: root.appendingPathComponent("scan"), plan: plan(required: ["beta"])))
        let first = try CaptureSession(directory: root.appendingPathComponent("scan"))
        let second = try sessionForOtherDirectory()
        XCTAssertNotEqual(first.snapshot.scanID, second.snapshot.scanID)
    }

    func testMalformedServerRequiredSlotsFailClosed() throws {
        let valid = try plan()
        var object = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(valid)) as? [String: Any])
        object["capture_submission_required_slots"] = ["outside-plan"]
        let invalid = try JSONDecoder().decode(ServedPlan.self, from: JSONSerialization.data(withJSONObject: object))
        XCTAssertThrowsError(try invalid.validate())
    }

    func testArchiveMinimumDoesNotReplaceCaptureOrFinalizationRequirements() throws {
        let ids = ["one", "two", "three", "four", "five"]
        let slots: [[String: Any]] = ids.enumerated().map { index, id in
            ["id": id, "archetype": "flat", "order": index + 1,
             "required_for_capture": index != 4, "required_for_finalization": true,
             "guide": ["key": "guide.\(id)", "title": id, "body": "Served instruction"]]
        }
        let served = try JSONDecoder().decode(ServedPlan.self, from: JSONSerialization.data(withJSONObject: [
            "name": "raw_fixture", "version": 2, "capture_api_enabled": true,
            "capture_submission_required_slots": Array(ids.prefix(2)), "slots": slots]))
        let session = try CaptureSession(directory: root.appendingPathComponent("five"), plan: served)
        XCTAssertEqual(served.requiredSlots, Set(ids))
        for (index, id) in ids.enumerated() {
            _ = try review(session, slot: id, value: CGFloat(index + 1) / 10)
            try session.accept(slotID: id)
            XCTAssertEqual(session.snapshot.readyForSubmissionIntegration, index == 4)
        }
    }
}

/// Alpha plan M5.2: a photo taken with the app's own camera is kept byte for byte, as a JPEG, with its
/// source ("ios_camera") and the moment the shutter was pressed.
final class CameraOriginalTests: XCTestCase {
    func testCameraJPEGIsKeptByteForByteWithItsSourceAndTime() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let store = try OriginalStore(directory: root)
        let helper = CaptureSessionTests()
        try FileManager.default.createDirectory(at: root.appendingPathComponent("src"), withIntermediateDirectories: true)
        helper.root = root.appendingPathComponent("src")
        let bytes = try Data(contentsOf: helper.image(0.4, orientation: 6))
        let shutter = Date(timeIntervalSince1970: 1_800_000_000.25)
        let photo = try store.importCameraJPEG(bytes, capturedAt: shutter, selectedAt: shutter.addingTimeInterval(3))
        XCTAssertEqual(photo.captureSource, "ios_camera")
        XCTAssertEqual(photo.capturedAt, shutter)
        XCTAssertEqual(photo.exifOrientation, 6)
        XCTAssertEqual(try Data(contentsOf: store.url(for: photo)), bytes)
        try store.verify(photo)
    }

    func testCameraImportRefusesAnythingButAJPEG() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let store = try OriginalStore(directory: root)
        XCTAssertThrowsError(try store.importCameraJPEG(Data("not a jpeg".utf8), capturedAt: Date())) {
            XCTAssertEqual($0 as? CaptureError, .unsupportedImage)
        }
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: root.path), [])
    }
}
