import Foundation
import XCTest
import ImageIO
import UniformTypeIdentifiers
import SuppliedPhotoCore
@testable import SuppliedPhotoUpload

private final class RegistryFixture: @unchecked Sendable {
    let lock = NSLock()
    var transports: [String: [RegistryTransport]] = [:]
    var contexts: [UploadServiceContext] = []
    var authorizationCalls = 0
    var rejected: [String] = []
    var holdRequests = false
    var authorizationGate: RegistryAuthorizationGate?
    var processingGate: RegistryAuthorizationGate?
    func factory(_ context: UploadServiceContext) -> RegistryTransport {
        lock.lock(); defer { lock.unlock() }
        let value = RegistryTransport(context.registration.sessionIdentifier, hold: holdRequests, beginGate: processingGate)
        transports[context.registration.sessionIdentifier, default: []].append(value); contexts.append(context)
        return value
    }
    func authorize(_ owner: String) async -> UploadAuthorization {
        lock.lock(); authorizationCalls += 1; let gate = authorizationGate; lock.unlock()
        await gate?.enter()
        return UploadAuthorization(accountID: owner, bearerToken: "synthetic-registry-secret", isCurrent: { true })
    }
    func reject(_ id: String) { lock.lock(); rejected.append(id); lock.unlock() }
    func counts() -> (Int,Int,Int) { lock.lock(); defer { lock.unlock() }; return (contexts.count,authorizationCalls,rejected.count) }
    func latest(_ id: String) -> RegistryTransport { lock.lock(); defer { lock.unlock() }; return transports[id]!.last! }
}
private actor RegistryAuthorizationGate {
    private var entered = false
    private var ready: CheckedContinuation<Void,Never>?
    private var held: CheckedContinuation<Void,Never>?
    func enter() async {
        await withCheckedContinuation { held = $0; entered = true; ready?.resume(); ready = nil }
    }
    func waitUntilEntered() async {
        if entered { return }
        await withCheckedContinuation { ready = $0 }
    }
    func release() { held?.resume(); held = nil }
}
private final class RegistryTransport: RegistryUploadTransport, @unchecked Sendable {
    let sessionIdentifier: String
    let hold: Bool
    let beginGate: RegistryAuthorizationGate?
    private let lock = NSLock()
    private var pending: CheckedContinuation<UploadResponse,Error>?
    private var startedWaiters: [CheckedContinuation<Void,Never>] = []
    private var callbacks: [@Sendable () -> Void] = []
    private var sent = 0, canceled = 0, checkpoints = 0
    private var began = 0, registered = 0
    private var terminalReady = false
    private(set) var retired = false
    init(_ id: String, hold: Bool, beginGate: RegistryAuthorizationGate?) {
        sessionIdentifier = id; self.hold = hold; self.beginGate = beginGate; terminalReady = beginGate != nil
    }
    func send(_ request: UploadRequest, bearer: String) async throws -> UploadResponse {
        try await withCheckedThrowingContinuation { continuation in
            lock.lock(); sent += 1
            let waiters = startedWaiters; startedWaiters = []
            if hold { pending = continuation }
            lock.unlock()
            waiters.forEach { $0.resume() }
            if !hold { continuation.resume(throwing: UploadFailure.networkInterrupted) }
        }
    }
    func waitForSend() async {
        await withCheckedContinuation { continuation in
            lock.lock(); let ready = sent > 0
            if !ready { startedWaiters.append(continuation) }
            lock.unlock()
            if ready { continuation.resume() }
        }
    }
    func cancelForAccountChange() async {
        lock.lock(); canceled += 1; retired = true; let old = pending; pending = nil; lock.unlock()
        old?.resume(throwing: UploadFailure.accountChanged)
    }
    func processingCheckpoint() async {
        lock.lock(); checkpoints += 1; terminalReady = true; let saved = callbacks; callbacks = []; lock.unlock()
        // Deliberately repeat each delegate notification. Service wrapper must
        // still invoke each distinct application completion once, on main.
        for callback in saved { callback(); callback() }
    }
    func processingBegan() async {
        await beginGate?.enter()
        lock.lock(); began += 1; terminalReady = false; lock.unlock()
    }
    func handleBackgroundEvents(completion: @escaping @Sendable () -> Void) {
        lock.lock(); registered += 1
        let terminalLatch = terminalReady
        if !terminalLatch { callbacks.append(completion) }
        lock.unlock()
        if terminalLatch { completion() }
    }
    func counts() -> (Int,Int,Int) { lock.lock(); defer { lock.unlock() }; return (sent,canceled,checkpoints) }
    func startCounts() -> (Int,Int) { lock.lock(); defer { lock.unlock() }; return (began,registered) }
}

final class UploadServiceTests: XCTestCase {
    var root: URL!
    let origin = try! UploadOrigin(baseURL: URL(string:"https://fixture.example.invalid")!)
    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent("registry-" + UUID().uuidString)
        try FileManager.default.createDirectory(at:root,withIntermediateDirectories:true)
        root = root.resolvingSymlinksInPath()
    }
    override func tearDownWithError() throws { try FileManager.default.removeItem(at:root) }
    private func service(_ fixture: RegistryFixture, at directory: URL? = nil) throws -> UploadService {
        try UploadService(containerRoot:directory ?? root,trustedOrigin:origin,
            transportFactory:{ fixture.factory($0) }, authorizationFactory:{ owner in { await fixture.authorize(owner) } },
            rejectBackgroundSession:{ fixture.reject($0) })
    }
    private func prepare(owner: String = "owner-A", prefix: String = "a") throws -> (String,String,UploadState) {
        let planData = try JSONSerialization.data(withJSONObject:["name":"served-fixture", "version":7,"capture_api_enabled":true,
            "capture_submission_required_slots":["front_flat"],"slots":[["id":"front_flat","archetype":"flat","order":1,
            "required_for_capture":true,"required_for_finalization":true,"guide":["key":"served","title":"Front","body":"Show full view"]]]])
        let plan = try JSONDecoder().decode(ServedPlan.self,from:planData)
        let scanPath = "scans/" + prefix, uploadPath = "uploads/" + prefix
        let scan = try CaptureSession(directory:root.appendingPathComponent(scanPath),plan:plan)
        let context = try XCTUnwrap(CGContext(data:nil,width:8,height:8,bitsPerComponent:8,bytesPerRow:32,
            space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.noneSkipLast.rawValue))
        context.setFillColor(CGColor(red:0.1,green:0.2,blue:0.3,alpha:1)); context.fill(CGRect(x:0,y:0,width:8,height:8))
        let data = NSMutableData(); let target = try XCTUnwrap(CGImageDestinationCreateWithData(data,UTType.jpeg.identifier as CFString,1,nil))
        CGImageDestinationAddImage(target,try XCTUnwrap(context.makeImage()),nil); XCTAssertTrue(CGImageDestinationFinalize(target))
        let source = root.appendingPathComponent(prefix + ".jpg"); try (data as Data).write(to:source)
        let selection = try scan.beginSelection(for:"front_flat")
        let photo = try scan.originals.importProviderFile(source,selectedAt:Date(timeIntervalSince1970:1700000000))
        try scan.receive(photo,for:selection); try scan.accept(slotID:"front_flat")
        let state = try UploadCoordinator.prepare(directory:root.appendingPathComponent(uploadPath),snapshot:scan.snapshot,
            originals:scan.originals,accountID:owner,sameComicAcknowledged:true)
        return (scanPath,uploadPath,state)
    }
    private func register(_ service: UploadService, _ prepared: (String,String,UploadState)) async throws -> UploadRegistration {
        try await service.registerPreparedScan(accountID:prepared.2.accountID,scanRelativeDirectory:prepared.0,uploadRelativeDirectory:prepared.1)
    }
    private func persist(_ state: UploadState, path: String) throws { try UploadDisk.write(state,to:root.appendingPathComponent(path).appendingPathComponent("upload.json")) }

    func testExplicitAccountRequiredAndDuplicateServiceOwnerRejected() async throws {
        let prepared = try prepare(); let fixture = RegistryFixture(); let owner = try service(fixture)
        do { _ = try await register(owner,prepared); XCTFail("Account must be selected explicitly") } catch {}
        XCTAssertThrowsError(try service(fixture)) { XCTAssertEqual($0 as? UploadServiceFailure,.alreadyOwned) }
        try await owner.switchAccount(to:"owner-A"); let entry = try await register(owner,prepared)
        let repeated = try await register(owner,prepared); XCTAssertEqual(entry,repeated)
        XCTAssertEqual(fixture.counts().0,0); XCTAssertEqual(fixture.counts().1,0)
        let text = try String(contentsOf:root.appendingPathComponent("upload-registry.json"))
        XCTAssertFalse(text.contains(root.path)); XCTAssertFalse(text.contains("synthetic-registry-secret"))
        try await owner.shutdown()
        let replacement = try service(fixture); try await replacement.shutdown()
    }

    func testOverlappingRestoreAndResumeUseOneTransportAndOneRun() async throws {
        let prepared = try prepare(); let fixture = RegistryFixture(); fixture.holdRequests = true
        let owner = try service(fixture); try await owner.switchAccount(to:"owner-A")
        let entry = try await register(owner,prepared)
        async let first = owner.restorePending(); async let second = owner.restorePending()
        _ = try await (first,second)
        let transport = fixture.latest(entry.sessionIdentifier); await transport.waitForSend()
        XCTAssertEqual(fixture.counts().0,1); XCTAssertEqual(transport.counts().0,1)
        try await owner.switchAccount(to:"owner-B")
        XCTAssertGreaterThanOrEqual(transport.counts().1,1)
        let oldState = try UploadDisk.read(UploadState.self,from:root.appendingPathComponent(prepared.1).appendingPathComponent("upload.json"))
        XCTAssertEqual(oldState.accountID,"owner-A"); XCTAssertEqual(oldState.attention,.accountChanged)
        let owned = try await owner.restorePending(); XCTAssertTrue(owned.isEmpty)
        try await owner.shutdown()
    }

    func testOrdinaryRestoreDoesNotRetryAttentionOrKnownFailedJob() async throws {
        for knownJob in [false,true] {
            let prepared = try prepare(prefix:knownJob ? "failed" : "attention")
            var state = prepared.2; state.phase = .needsAttention; state.attention = .networkInterrupted
            if knownJob { state.jobID = "known-job"; state.manifestSHA256 = String(repeating:"a",count:64); state.serverSubmissionState = "failed"; state.attention = .serverRejected }
            try persist(state,path:prepared.1)
            let fixture = RegistryFixture(); let owner = try service(fixture)
            try await owner.switchAccount(to:"owner-A"); let entry = try await register(owner,prepared)
            _ = try await owner.restorePending()
            XCTAssertEqual(fixture.counts().1,0); XCTAssertEqual(fixture.latest(entry.sessionIdentifier).counts().0,0)
            let restored = try await owner.state(sessionIdentifier:entry.sessionIdentifier)
            XCTAssertEqual(restored,state)
            try await owner.shutdown()
        }
    }

    func testUnknownAndWrongOwnerCallbacksRejectedWithoutAuthorization() async throws {
        let prepared = try prepare(); let fixture = RegistryFixture(); let owner = try service(fixture)
        try await owner.switchAccount(to:"owner-A"); let entry = try await register(owner,prepared)
        try await owner.switchAccount(to:"owner-B")
        let done = expectation(description:"two rejected callbacks"); done.expectedFulfillmentCount = 2
        for identifier in [entry.sessionIdentifier,"unknown-system-session"] {
            await owner.handleBackgroundEvents(identifier:identifier) { XCTAssertTrue(Thread.isMainThread); done.fulfill() }
        }
        await fulfillment(of:[done],timeout:2)
        XCTAssertEqual(fixture.counts().0,0); XCTAssertEqual(fixture.counts().1,0); XCTAssertEqual(fixture.counts().2,2)
        try await owner.shutdown()
    }

    func testTerminalCallbacksRestoreBeforeViewAndEachCompletesExactlyOnce() async throws {
        let prepared = try prepare(); var state = prepared.2
        state.phase = .needsAttention; state.jobID = "failed-job"; state.serverSubmissionState = "failed"
        state.manifestSHA256 = String(repeating:"b",count:64); state.attention = .serverRejected
        try persist(state,path:prepared.1)
        let fixture = RegistryFixture(); let owner = try service(fixture)
        try await owner.switchAccount(to:"owner-A"); let entry = try await register(owner,prepared)
        let done = expectation(description:"distinct callback completions"); done.expectedFulfillmentCount = 2; done.assertForOverFulfill = true
        for _ in 0..<2 { await owner.handleBackgroundEvents(identifier:entry.sessionIdentifier) { XCTAssertTrue(Thread.isMainThread); done.fulfill() } }
        await fulfillment(of:[done],timeout:2)
        XCTAssertEqual(fixture.counts().0,1); XCTAssertEqual(fixture.counts().1,0)
        let transport = fixture.latest(entry.sessionIdentifier); XCTAssertEqual(transport.counts().0,0); XCTAssertEqual(transport.counts().2,2)
        let current = try await owner.state(sessionIdentifier:entry.sessionIdentifier); XCTAssertEqual(current,state)
        try await owner.shutdown()
    }

    func testRelocationPreservesIDsAndResolvesCurrentContainer() async throws {
        let prepared = try prepare(); let firstFixture = RegistryFixture(); let first = try service(firstFixture)
        try await first.switchAccount(to:"owner-A"); let entry = try await register(first,prepared); try await first.shutdown()
        let oldRoot = root!; let moved = root.deletingLastPathComponent().appendingPathComponent("relocated-" + UUID().uuidString)
        try FileManager.default.moveItem(at:oldRoot,to:moved); root = moved
        let fixture = RegistryFixture(); let restored = try service(fixture)
        try await restored.switchAccount(to:"owner-A")
        let state = try await restored.state(sessionIdentifier:entry.sessionIdentifier)
        XCTAssertEqual(state.scanID,prepared.2.scanID); XCTAssertEqual(state.clientSubmissionID,prepared.2.clientSubmissionID)
        XCTAssertTrue(fixture.contexts[0].scanDirectory.path.hasPrefix(moved.path + "/"))
        XCTAssertFalse(fixture.contexts[0].scanDirectory.path.hasPrefix(oldRoot.path + "/"))
        try await restored.shutdown()
    }

    func testSameOwnerSwitchCancelsDrainsThenCreatesFreshTransport() async throws {
        let prepared = try prepare(); let fixture = RegistryFixture(); fixture.holdRequests = true
        let owner = try service(fixture); try await owner.switchAccount(to:"owner-A"); let entry = try await register(owner,prepared)
        _ = try await owner.restorePending(); let old = fixture.latest(entry.sessionIdentifier); await old.waitForSend()
        try await owner.switchAccount(to:"owner-A")
        _ = try await owner.state(sessionIdentifier:entry.sessionIdentifier)
        let new = fixture.latest(entry.sessionIdentifier)
        XCTAssertFalse(old === new); XCTAssertEqual(fixture.counts().0,2); XCTAssertEqual(new.counts().0,0)
        XCTAssertGreaterThanOrEqual(old.counts().1,1)
        XCTAssertTrue(old.retired)
        try await owner.shutdown()
    }

    func testImmediateExplicitRetryAfterFailureStartsFreshRun() async throws {
        let prepared = try prepare(); let fixture = RegistryFixture(); let owner = try service(fixture)
        try await owner.switchAccount(to:"owner-A"); let entry = try await register(owner,prepared)
        for expectedAttempts in 1...3 {
            do { _ = try await owner.resume(sessionIdentifier:entry.sessionIdentifier); XCTFail("Synthetic failure expected") }
            catch { XCTAssertEqual(error as? UploadFailure,.networkInterrupted) }
            XCTAssertEqual(fixture.latest(entry.sessionIdentifier).counts().0,expectedAttempts)
        }
        XCTAssertEqual(fixture.counts().0,1)
        try await owner.shutdown()
    }

    func testAttachedServiceOwnershipSurvivesDroppedViewReferenceUntilShutdown() async throws {
        let prepared = try prepare(); let fixture = RegistryFixture()
        var owner: UploadService? = try service(fixture)
        weak var retained = owner
        try await owner!.switchAccount(to:"owner-A"); let entry = try await register(owner!,prepared)
        _ = try await owner!.state(sessionIdentifier:entry.sessionIdentifier)
        owner = nil
        XCTAssertNotNil(retained)
        XCTAssertThrowsError(try service(fixture))
        try await retained?.shutdown()
        let replacement = try service(fixture); try await replacement.shutdown()
    }

    func testTraversalSymlinksAndWrongScanMappingFailBeforeTransport() async throws {
        let prepared = try prepare(); let other = try prepare(prefix:"other")
        let fixture = RegistryFixture(); let owner = try service(fixture); try await owner.switchAccount(to:"owner-A")
        for path in ["../scans/a","/scans/a","scans//a",other.0] {
            do { _ = try await owner.registerPreparedScan(accountID:"owner-A",scanRelativeDirectory:path,uploadRelativeDirectory:prepared.1); XCTFail("Invalid path/mapping accepted") } catch {}
        }
        let link = root.appendingPathComponent("scan-link")
        try FileManager.default.createSymbolicLink(at:link,withDestinationURL:root.appendingPathComponent(prepared.0))
        do { _ = try await owner.registerPreparedScan(accountID:"owner-A",scanRelativeDirectory:"scan-link",uploadRelativeDirectory:prepared.1); XCTFail("Symlink accepted") } catch {}
        let uploadLink = root.appendingPathComponent("upload-link")
        try FileManager.default.createSymbolicLink(at:uploadLink,withDestinationURL:root.appendingPathComponent(prepared.1))
        do { _ = try await owner.registerPreparedScan(accountID:"owner-A",scanRelativeDirectory:prepared.0,uploadRelativeDirectory:"upload-link"); XCTFail("Upload symlink accepted") } catch {}
        let photo = prepared.2.assets[0].photo
        let original = root.appendingPathComponent(prepared.0).appendingPathComponent("originals/" + photo.id.uuidString + ".jpg")
        try FileManager.default.removeItem(at:original)
        try FileManager.default.createSymbolicLink(at:original,withDestinationURL:root.appendingPathComponent("a.jpg"))
        do { _ = try await register(owner,prepared); XCTFail("Original symlink accepted") } catch {}
        XCTAssertEqual(fixture.counts().0,0); XCTAssertEqual(fixture.counts().1,0)
        try await owner.shutdown()
    }

    func testTamperedTransferJournalRefusesRestoration() async throws {
        let prepared = try prepare(); let fixture = RegistryFixture(); let first = try service(fixture)
        try await first.switchAccount(to:"owner-A"); let entry = try await register(first,prepared); try await first.shutdown()
        let journal = TransferJournal(accountID:"wrong-owner",sessionIdentifier:entry.sessionIdentifier,origin:origin.baseURL,attempts:[])
        try UploadDisk.write(journal,to:root.appendingPathComponent(prepared.1).appendingPathComponent("background-transfers.json"))
        let restored = try service(fixture); try await restored.switchAccount(to:"owner-A")
        do { _ = try await restored.restorePending(); XCTFail("Wrong transfer journal accepted") } catch {}
        XCTAssertEqual(fixture.counts().0,0); XCTAssertEqual(fixture.counts().1,0)
        try await restored.shutdown()
    }

    func testCallbackDuringExplicitAttentionRetryWaitsForActiveRunCheckpoint() async throws {
        let prepared = try prepare(); var state = prepared.2; state.phase = .needsAttention; state.attention = .networkInterrupted
        try persist(state,path:prepared.1)
        let fixture = RegistryFixture(); let gate = RegistryAuthorizationGate(); fixture.authorizationGate = gate
        let owner = try service(fixture); try await owner.switchAccount(to:"owner-A"); let entry = try await register(owner,prepared)
        let run = Task { try await owner.resume(sessionIdentifier:entry.sessionIdentifier) }
        await gate.waitUntilEntered()
        let done = expectation(description:"callback after active retry settles")
        await owner.handleBackgroundEvents(identifier:entry.sessionIdentifier) { done.fulfill() }
        let transport = fixture.latest(entry.sessionIdentifier)
        XCTAssertEqual(transport.counts().2,0,"Disk attention is stale while an explicit run is in flight")
        fixture.authorizationGate = nil
        await gate.release()
        do { _ = try await run.value; XCTFail("Synthetic failure expected") } catch {}
        await fulfillment(of:[done],timeout:2)
        XCTAssertEqual(transport.counts().2,1)
        try await owner.shutdown()
    }

    func testColdBackgroundCallbackRestoresAndLaunchesWithoutView() async throws {
        let prepared = try prepare(); let fixture = RegistryFixture(); let first = try service(fixture)
        try await first.switchAccount(to:"owner-A"); let entry = try await register(first,prepared); try await first.shutdown()
        let restored = try service(fixture); try await restored.switchAccount(to:"owner-A")
        let done = expectation(description:"cold callback processed")
        await restored.handleBackgroundEvents(identifier:entry.sessionIdentifier) { done.fulfill() }
        await fulfillment(of:[done],timeout:2)
        XCTAssertEqual(fixture.counts().0,1); XCTAssertEqual(fixture.latest(entry.sessionIdentifier).counts().0,1)
        let state = try await restored.state(sessionIdentifier:entry.sessionIdentifier)
        XCTAssertEqual(state.clientSubmissionID,prepared.2.clientSubmissionID); XCTAssertEqual(state.attention,.networkInterrupted)
        try await restored.shutdown()
    }

    func testComponentBoundaryAllowsDistinctSiblingPrefixDirectories() async throws {
        let a = try prepare(prefix:"a"), sibling = try prepare(prefix:"a-evil")
        let fixture = RegistryFixture(); let owner = try service(fixture); try await owner.switchAccount(to:"owner-A")
        _ = try await register(owner,a); _ = try await register(owner,sibling)
        let entries = try await owner.registeredSessions(); XCTAssertEqual(entries.count,2)
        try await owner.shutdown()
    }

    func testChangedConfiguredOriginRejectsRegistryWithoutTransport() async throws {
        let prepared = try prepare(); let fixture = RegistryFixture(); let first = try service(fixture)
        try await first.switchAccount(to:"owner-A"); _ = try await register(first,prepared); try await first.shutdown()
        XCTAssertThrowsError(try UploadService(containerRoot:root,trustedOrigin:UploadOrigin(baseURL:URL(string:"https://other.example.invalid")!),
            transportFactory:{ fixture.factory($0) },authorizationFactory:{ owner in { await fixture.authorize(owner) } },rejectBackgroundSession:{ fixture.reject($0) }))
        XCTAssertEqual(fixture.counts().0,0); XCTAssertEqual(fixture.counts().1,0)
    }

    func testCallbackWaitsForQueuedRunToClearPreviousTerminalLatch() async throws {
        let prepared = try prepare(); var state = prepared.2; state.phase = .needsAttention; state.attention = .networkInterrupted
        try persist(state,path:prepared.1)
        let fixture = RegistryFixture(); let gate = RegistryAuthorizationGate(); fixture.processingGate = gate
        let owner = try service(fixture); try await owner.switchAccount(to:"owner-A"); let entry = try await register(owner,prepared)
        let run = Task { try await owner.resume(sessionIdentifier:entry.sessionIdentifier) }
        await gate.waitUntilEntered()
        let done = expectation(description:"callback only after real begin and durable settlement")
        let routing = Task { await owner.handleBackgroundEvents(identifier:entry.sessionIdentifier) { done.fulfill() } }
        // Bound the observation window while the real begin is deliberately
        // blocked: a transport with the previous terminal latch would invoke
        // the callback immediately if the service registered it too early.
        try await Task.sleep(nanoseconds:20_000_000)
        let transport = fixture.latest(entry.sessionIdentifier)
        XCTAssertEqual(transport.startCounts().1,0)
        await gate.release()
        do { _ = try await run.value; XCTFail("Synthetic failure expected") } catch {}
        await routing.value
        await fulfillment(of:[done],timeout:2)
        XCTAssertEqual(transport.startCounts().0,1,"Callback must not call processingBegan a second time")
        XCTAssertEqual(transport.startCounts().1,1)
        try await owner.shutdown()
    }
}
