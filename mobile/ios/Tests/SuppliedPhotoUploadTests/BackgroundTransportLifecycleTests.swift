import XCTest
@testable import SuppliedPhotoUpload

private final class CallbackCounter: @unchecked Sendable {
    private let lock = NSLock(); private var count = 0
    func call() { lock.lock(); count += 1; lock.unlock() }
    var value: Int { lock.lock(); defer { lock.unlock() }; return count }
}
final class BackgroundTransportLifecycleTests: XCTestCase {
    private var root: URL!
    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }
    override func tearDownWithError() throws { try FileManager.default.removeItem(at: root) }
    private func runReady(_ barrier: inout BackgroundEventBarrier) { barrier.takeReady().forEach { $0() } }
    func testFinishEventsWaitsForDurableProcessingThenCallsExactlyOnce() {
        var barrier = BackgroundEventBarrier(); let count = CallbackCounter()
        barrier.register({ count.call() }, outstandingOSWork: true)
        barrier.beginEvents(); barrier.response(taskID: 1, ordinal: 0, liveSuccessorOrdinal: nil)
        barrier.finishEvents(); runReady(&barrier); XCTAssertEqual(count.value, 0)
        barrier.committedTerminalState(); runReady(&barrier); runReady(&barrier)
        XCTAssertEqual(count.value, 1)
    }
    func testCheckpointBeforeFinishCannotReleaseUntilEventsDrained() {
        var barrier = BackgroundEventBarrier(); let count = CallbackCounter()
        barrier.register({ count.call() }, outstandingOSWork: false)
        barrier.response(taskID: 1, ordinal: 0, liveSuccessorOrdinal: nil)
        barrier.committedTerminalState(); runReady(&barrier); XCTAssertEqual(count.value, 0)
        barrier.finishEvents(); runReady(&barrier); XCTAssertEqual(count.value, 1)
    }
    func testOrphanResultBeforeHandlerAndReattachWaitsForNextScheduledTask() {
        var barrier = BackgroundEventBarrier(); let count = CallbackCounter()
        barrier.beginEvents(); barrier.response(taskID: 1, ordinal: 0, liveSuccessorOrdinal: nil)
        barrier.finishEvents(); barrier.register({ count.call() }, outstandingOSWork: false)
        runReady(&barrier); XCTAssertEqual(count.value, 0)
        barrier.scheduledNextTask(); runReady(&barrier); XCTAssertEqual(count.value, 1)
        // A scheduling checkpoint cannot certify the successor's response.
        barrier.beginEvents(); barrier.response(taskID: 2, ordinal: 1, liveSuccessorOrdinal: nil)
        barrier.register({ count.call() }, outstandingOSWork: false); barrier.finishEvents()
        runReady(&barrier); XCTAssertEqual(count.value, 1)
        barrier.committedTerminalState(); runReady(&barrier); XCTAssertEqual(count.value, 2)
    }
    func testMultiplePendingAndLateHandlersAreNeverOverwritten() {
        var barrier = BackgroundEventBarrier(); let count = CallbackCounter()
        for _ in 0..<3 { barrier.register({ count.call() }, outstandingOSWork: false) }
        barrier.finishEvents(); runReady(&barrier); XCTAssertEqual(count.value, 3)
        for _ in 0..<2 { barrier.register({ count.call() }, outstandingOSWork: false); runReady(&barrier) }
        runReady(&barrier); XCTAssertEqual(count.value, 5)
    }
    func testTrustOnlyWakeAndNewActiveWakeHaveSeparateDrain() {
        var barrier = BackgroundEventBarrier(); let count = CallbackCounter()
        barrier.register({ count.call() }, outstandingOSWork: false)
        barrier.beginEvents(); barrier.finishEvents(); runReady(&barrier); XCTAssertEqual(count.value, 1)
        barrier.register({ count.call() }, outstandingOSWork: true)
        runReady(&barrier); XCTAssertEqual(count.value, 1)
        barrier.beginEvents(); barrier.finishEvents(); runReady(&barrier); XCTAssertEqual(count.value, 2)
    }
    func testLateOldResultUsesVerifiedLiveSuccessorButSuccessorResultCreatesDebt() throws {
        var barrier = BackgroundEventBarrier(); let count = CallbackCounter()
        barrier.scheduledNextTask() // A scheduled, then B durably scheduled/resumed.
        barrier.scheduledNextTask()
        let marker = root.appendingPathComponent("reconciliation.json")
        try barrier.recordResponse(taskID: 1, ordinal: 0, liveSuccessorOrdinal: 1) {
            try UploadDisk.write(["old_task": 1, "reconciled": 1], to: marker)
        }
        XCTAssertTrue(FileManager.default.fileExists(atPath: marker.path))
        barrier.register({ count.call() }, outstandingOSWork: false); barrier.finishEvents()
        runReady(&barrier); XCTAssertEqual(count.value, 1)
        barrier.beginEvents(); barrier.response(taskID: 2, ordinal: 1, liveSuccessorOrdinal: nil)
        barrier.register({ count.call() }, outstandingOSWork: false); barrier.finishEvents()
        runReady(&barrier); XCTAssertEqual(count.value, 1)
        barrier.scheduledNextTask(); runReady(&barrier); XCTAssertEqual(count.value, 2)
    }
    func testUnknownRestoredOrCompletedSuccessorCannotCheckpointOldResponse() {
        for successor: Int? in [nil, 0] {
            var barrier = BackgroundEventBarrier(); let count = CallbackCounter()
            barrier.response(taskID: 1, ordinal: 0, liveSuccessorOrdinal: successor)
            barrier.register({ count.call() }, outstandingOSWork: false); barrier.finishEvents()
            runReady(&barrier); XCTAssertEqual(count.value, 0)
            barrier.committedTerminalState(); runReady(&barrier); XCTAssertEqual(count.value, 1)
        }
    }
    func testFailedJournalMarkerDoesNotUseLiveSuccessorAsCheckpoint() throws {
        var barrier = BackgroundEventBarrier(); let count = CallbackCounter()
        // Writing a file over a directory fails on the actual journal write path.
        let impossible = root.appendingPathComponent("marker.json")
        try FileManager.default.createDirectory(at: impossible, withIntermediateDirectories: false)
        XCTAssertThrowsError(try barrier.recordResponse(taskID: 1, ordinal: 0, liveSuccessorOrdinal: 1) {
            try UploadDisk.write(["reconciled": 1], to: impossible)
        })
        barrier.register({ count.call() }, outstandingOSWork: false); barrier.finishEvents()
        runReady(&barrier); XCTAssertEqual(count.value, 0)
        // Only a subsequently durable coordinator attention state can release it.
        try UploadDisk.write(["attention": "invalidJournal"], to: root.appendingPathComponent("upload.json"))
        barrier.committedTerminalState(); runReady(&barrier); XCTAssertEqual(count.value, 1)
    }
    func testLateCancellationAfterTerminalCheckpointDoesNotHangAndRetryClearsLatch() {
        var barrier = BackgroundEventBarrier(); let count = CallbackCounter()
        barrier.committedTerminalState()
        barrier.beginEvents(); barrier.response(taskID: 1, ordinal: 0, liveSuccessorOrdinal: nil)
        barrier.register({ count.call() }, outstandingOSWork: false); barrier.finishEvents()
        runReady(&barrier); XCTAssertEqual(count.value, 1)
        barrier.beginSend(); barrier.beginEvents()
        barrier.response(taskID: 2, ordinal: 1, liveSuccessorOrdinal: nil)
        barrier.register({ count.call() }, outstandingOSWork: false); barrier.finishEvents()
        runReady(&barrier); XCTAssertEqual(count.value, 1)
        barrier.committedTerminalState(); runReady(&barrier); XCTAssertEqual(count.value, 2)
    }
    func testDownloadBytesSurviveTemporaryFileDeletionAndNeverPersistResponseCopy() throws {
        let temporary = root.appendingPathComponent("download.tmp")
        let bytes = Data("{\"submission_id\":\"synthetic\"}".utf8); try bytes.write(to: temporary)
        let body = try BackgroundDownloadBody.consume(temporary, status: 200)
        try FileManager.default.removeItem(at: temporary)
        XCTAssertEqual(body, bytes)
        XCTAssertTrue(try FileManager.default.contentsOfDirectory(atPath: root.path).isEmpty)
    }
    func testDownloadBoundariesAndErrorBodies() throws {
        let file = root.appendingPathComponent("download.tmp")
        let maximum = Data(repeating: 7, count: BackgroundDownloadBody.limit); try maximum.write(to: file)
        XCTAssertEqual(try BackgroundDownloadBody.consume(file, status: 200).count, maximum.count)
        XCTAssertTrue(try BackgroundDownloadBody.consume(file, status: 401).isEmpty)
        try (maximum + Data([8])).write(to: file)
        XCTAssertThrowsError(try BackgroundDownloadBody.consume(file, status: 200))
        XCTAssertThrowsError(try BackgroundDownloadBody.consume(file, status: 500))
        XCTAssertThrowsError(try BackgroundDownloadBody.consume(file, status: nil))
    }
    func testDownloadRejectsNonregularAndSymbolicFiles() throws {
        XCTAssertThrowsError(try BackgroundDownloadBody.consume(root, status: 200))
        let original = root.appendingPathComponent("original"); try Data("x".utf8).write(to: original)
        let link = root.appendingPathComponent("link")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: original)
        XCTAssertThrowsError(try BackgroundDownloadBody.consume(link, status: 200))
    }
    func testDownloadBindingHasNoBodyOrCredentialsAndRejectsForgedKinds() throws {
        let origin = try UploadOrigin(baseURL: URL(string: "https://example.invalid")!)
        let binding = TransferBinding(taskID: 1, operationID: "read-one", accountID: "owner", sessionIdentifier: "session",
            url: try origin.url("capture-submissions", "one"), method: "GET", kind: .download,
            bodyFilename: nil, bodyRootFingerprint: nil, bodySHA256: nil, createdAt: "2026-09-12T12:00:00Z")
        try binding.validate(origin: origin)
        let data = try JSONEncoder().encode(binding); let json = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(json["kind"] as? String, "download"); XCTAssertNil(json["bodyFilename"])
        XCTAssertNil(json["Authorization"]); XCTAssertNil(json["bearer"])
        for field in ["bodyFilename", "bodyRootFingerprint", "bodySHA256"] {
            var bad = json; bad[field] = "unexpected"
            let decoded = try JSONDecoder().decode(TransferBinding.self, from: JSONSerialization.data(withJSONObject: bad))
            XCTAssertThrowsError(try decoded.validate(origin: origin))
        }
        var bad = json; bad["method"] = "PUT"
        XCTAssertThrowsError(try JSONDecoder().decode(TransferBinding.self, from: JSONSerialization.data(withJSONObject: bad)).validate(origin: origin))
    }
    func testLegacyUploadBindingRetainsIdentityAndRelocationFingerprint() throws {
        let origin = try UploadOrigin(baseURL: URL(string: "https://example.invalid")!)
        let binding = TransferBinding(taskID: 1, operationID: "asset-one", accountID: "owner", sessionIdentifier: "session",
            url: try origin.url("capture-submissions", "one", "slots", "front_flat"), method: "PUT", kind: .upload,
            bodyFilename: "immutable.multipart", bodyRootFingerprint: String(repeating: "a", count: 64),
            bodySHA256: String(repeating: "b", count: 64), createdAt: "2026-09-12T12:00:00Z")
        var legacy = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(binding)) as? [String: Any]); legacy.removeValue(forKey: "kind")
        let decoded = try JSONDecoder().decode(TransferBinding.self, from: JSONSerialization.data(withJSONObject: legacy))
        XCTAssertEqual(decoded, binding); try decoded.validate(origin: origin)
        legacy["bodyFilename"] = "../elsewhere"
        XCTAssertThrowsError(try JSONDecoder().decode(TransferBinding.self, from: JSONSerialization.data(withJSONObject: legacy)).validate(origin: origin))
    }
}

extension BackgroundTransportLifecycleTests {
    func testRetirementRegistrationPrecedesImmediateInvalidationAndIsIdempotent() async {
        var state = BackgroundSessionRetirement(); var starts = 0
        await withCheckedContinuation { continuation in
            if state.register(continuation) { starts += 1; state.complete().forEach { $0.resume() } }
        }
        XCTAssertTrue(state.finished); XCTAssertEqual(starts, 1)
        await withCheckedContinuation { continuation in
            if state.register(continuation) { starts += 1 }
        }
        XCTAssertEqual(starts, 1); XCTAssertTrue(state.complete().isEmpty)
    }
    func testRetirementCallbackBeforeWaiterRegistrationReturnsWithoutRestart() async {
        var state = BackgroundSessionRetirement()
        XCTAssertTrue(state.complete().isEmpty)
        await withCheckedContinuation { continuation in
            XCTAssertFalse(state.register(continuation))
        }
        XCTAssertTrue(state.finished)
    }
    func testMultipleRetirementWaitersResumeTogetherOnlyAfterInvalidation() async {
        actor Holder {
            var retirement = BackgroundSessionRetirement(); var starts = 0
            func wait(_ registered: XCTestExpectation) async {
                await withCheckedContinuation { continuation in
                    if retirement.register(continuation) { starts += 1 }
                    registered.fulfill()
                }
            }
            func invalidate() { retirement.complete().forEach { $0.resume() } }
            func count() -> Int { starts }
        }
        let holder = Holder(); let registered = expectation(description: "both retirement callers registered"); registered.expectedFulfillmentCount = 2
        let one = Task { await holder.wait(registered) }; let two = Task { await holder.wait(registered) }
        await fulfillment(of: [registered], timeout: 2)
        let starts = await holder.count(); XCTAssertEqual(starts, 1)
        await holder.invalidate(); await one.value; await two.value
    }
    func testNewProcessingBeforeAuthCannotUsePreviousTerminalLatchOrEmptyDebt() {
        var barrier = BackgroundEventBarrier(); let count = CallbackCounter()
        barrier.committedTerminalState(); barrier.finishEvents()
        barrier.beginSend() // Processing-start boundary also precedes auth acquisition.
        barrier.register({ count.call() }, outstandingOSWork: false)
        runReady(&barrier); XCTAssertEqual(count.value, 0)
        barrier.beginEvents(); barrier.response(taskID: 1, ordinal: 0, liveSuccessorOrdinal: nil)
        barrier.finishEvents(); runReady(&barrier); XCTAssertEqual(count.value, 0)
        barrier.scheduledNextTask(); runReady(&barrier); XCTAssertEqual(count.value, 1)
    }
}
