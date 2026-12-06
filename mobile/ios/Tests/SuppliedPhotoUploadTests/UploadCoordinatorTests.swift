import XCTest
import ImageIO
import UniformTypeIdentifiers
import SuppliedPhotoCore
@testable import SuppliedPhotoUpload

private actor Account {
    var id = "owner-a"
    var token = "sentinel-secret-never-persist"
    var acquisitionFails = false
    var acquisitionCount = 0
    var generation = 0
    func current() throws -> UploadAuthorization {
        acquisitionCount += 1
        if acquisitionFails { throw UploadFailure.authenticationRequired }
        let epoch = generation
        return UploadAuthorization(accountID: id, bearerToken: token, isCurrent: { await self.isCurrent(epoch) })
    }
    func failFurtherAcquisition() { acquisitionFails = true }
    func isCurrent(_ epoch: Int) -> Bool { generation == epoch }
    func switchOwner() { generation += 1; id = "owner-b" }
    func logoutAndReloginSameOwner() { generation += 1 }
}
private actor ValidityGate {
    private var ready = false
    private var waiter: CheckedContinuation<Void,Never>?
    private var check: CheckedContinuation<Bool,Never>?
    func validate() async -> Bool {
        await withCheckedContinuation { continuation in
            check = continuation; ready = true; waiter?.resume(); waiter = nil
        }
    }
    func waitUntilChecking() async {
        if ready { return }
        await withCheckedContinuation { waiter = $0 }
    }
    func release() { check?.resume(returning:true); check = nil }
}
private actor Server: UploadTransport {
    enum Fault { case none, lostCreate, lostUpload, lostComplete, lostCompleteThenFailed, badHash, badProvenance, draftCompletion, unauthorized }
    let frozen: UploadState
    var fault: Fault
    var archived = Set<String>()
    var serverState = "archived"
    var calls: [String] = []
    var bodies: [String: Data] = [:]
    var cancelCount = 0
    var checkpointDirectory: URL?
    var checkpointCount = 0
    var processingBeginCount = 0
    func processingBegan() async { processingBeginCount += 1 }
    var checkpointStates: [UploadState] = []
    func observeCheckpoints(in directory: URL) { checkpointDirectory = directory }
    func processingCheckpoint() async {
        checkpointCount += 1
        if let checkpointDirectory {
            do { checkpointStates.append(try UploadDisk.read(UploadState.self,from:checkpointDirectory.appendingPathComponent("upload.json"))) }
            catch { XCTFail("Processing checkpoint before durable upload state: \(error)") }
        }
    }
    func observedCheckpoints() -> [UploadState] { checkpointStates }
    func checkpointCalls() -> Int { checkpointCount }
    var afterUpload: (@Sendable () async -> Void)?
    var afterComplete: (@Sendable () async -> Void)?
    init(_ frozen: UploadState, fault: Fault = .none, afterUpload: (@Sendable () async -> Void)? = nil,
         afterComplete: (@Sendable () async -> Void)? = nil) {
        self.frozen = frozen; self.fault = fault; self.afterUpload = afterUpload; self.afterComplete = afterComplete
    }
    func asset(_ value: FrozenAsset) -> [String: Any] {
        ["submission_id":"server-1", "asset_id":"asset-" + value.slot, "client_asset_id":value.clientAssetID,
         "slot":value.slot, "byte_size":value.photo.byteSize,
         "sha256":fault == .badHash ? String(repeating:"0",count:64) : value.photo.sha256,
         "archived_at":"2026-09-12T12:00:00.123Z", "state":"current",
         "capture_source":fault == .badProvenance ? "unknown" : "ios_photo_library",
         "selected_at":value.selectedAtWire, "captured_at":"2020-01-02T03:04:05Z"]
    }
    func submission() -> [String: Any] {
        ["submission_id":"server-1", "client_submission_id":frozen.clientSubmissionID,
         "capture_plan":frozen.capturePlan, "contract_version":"capture_v1", "state":serverState,
         "assets":frozen.assets.filter { archived.contains($0.slot) }.map(asset)]
    }
    func response(_ object: [String: Any]) throws -> UploadResponse { UploadResponse(status:200,body:try JSONSerialization.data(withJSONObject:object,options:[.sortedKeys])) }
    func send(_ request: UploadRequest, bearer: String) async throws -> UploadResponse {
        calls.append(request.method + " " + request.url.path)
        XCTAssertEqual(bearer,"sentinel-secret-never-persist")
        if let file = request.bodyFile { bodies[request.operationID] = try Data(contentsOf:file) }
        if fault == .unauthorized { fault = .none; return UploadResponse(status:401,body:Data("ignored raw failure".utf8)) }
        if request.method == "GET" { return try response(submission()) }
        if request.url.lastPathComponent == "capture-submissions" {
            if fault == .lostCreate { fault = .none; throw UploadFailure.networkInterrupted }
            return try response(submission())
        }
        if request.method == "PUT" {
            let slot = request.url.lastPathComponent; archived.insert(slot)
            await afterUpload?()
            if fault == .lostUpload { fault = .none; throw UploadFailure.networkInterrupted }
            return try response(asset(try XCTUnwrap(frozen.assets.first { $0.slot == slot })))
        }
        if fault == .lostCompleteThenFailed { serverState = "failed"; fault = .none; throw UploadFailure.networkInterrupted }
        if fault == .lostComplete { serverState = "queued"; fault = .none; throw UploadFailure.networkInterrupted }
        if serverState != "failed" { serverState = "queued" }
        await afterComplete?()
        return try response(["submission_id":"server-1", "state":fault == .draftCompletion ? "archived" : serverState, "job_id":"job-one", "manifest_sha256":String(repeating:"a",count:64)])
    }
    func cancelForAccountChange() async { cancelCount += 1 }
    func counts() -> [String] { calls }
    func allBodies() -> [String: Data] { bodies }
    func cancellations() -> Int { cancelCount }
}

final class UploadCoordinatorTests: XCTestCase {
    var root: URL!
    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at:root,withIntermediateDirectories:true)
    }
    override func tearDownWithError() throws { try FileManager.default.removeItem(at:root) }
    func plan() throws -> ServedPlan {
        let slots: [[String:Any]] = ["front_flat","back_flat","front_angled"].enumerated().map { index,id in
            ["id":id,"archetype":"flat","order":index+1,"required_for_capture":id != "front_angled", "required_for_finalization":false,
             "guide":["key":id,"title":id,"body":"Show full view"]]
        }
        return try JSONDecoder().decode(ServedPlan.self,from:JSONSerialization.data(withJSONObject:["name":"five_view_acquisition_v1","version":1,"capture_api_enabled":true,"capture_submission_required_slots":["front_flat","back_flat"],"slots":slots]))
    }
    func jpeg(_ color: CGFloat) throws -> URL {
        let context = try XCTUnwrap(CGContext(data:nil,width:16,height:8,bitsPerComponent:8,bytesPerRow:64,space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.noneSkipLast.rawValue))
        context.setFillColor(CGColor(red:color,green:0.2,blue:0.5,alpha:1));context.fill(CGRect(x:0,y:0,width:16,height:8))
        let data = NSMutableData(); let target = try XCTUnwrap(CGImageDestinationCreateWithData(data,UTType.jpeg.identifier as CFString,1,nil))
        CGImageDestinationAddImage(target,try XCTUnwrap(context.makeImage()),[kCGImagePropertyOrientation:6] as CFDictionary)
        XCTAssertTrue(CGImageDestinationFinalize(target));let url = root.appendingPathComponent(UUID().uuidString + ".jpg");try (data as Data).write(to:url);return url
    }
    func prepared() throws -> (CaptureSession, UploadState, URL) {
        let session = try CaptureSession(directory:root.appendingPathComponent("scan"),plan:plan())
        for (i,slot) in ["front_flat","back_flat"].enumerated() {
            let request = try session.beginSelection(for:slot)
            let photo = try session.originals.importProviderFile(jpeg(CGFloat(i)/2),selectedAt:Date(timeIntervalSince1970:1_700_000_000.123456))
            try session.receive(photo,for:request);try session.accept(slotID:slot)
        }
        let dir = root.appendingPathComponent("upload")
        return (session,try UploadCoordinator.prepare(directory:dir,snapshot:session.snapshot,originals:session.originals,accountID:"owner-a",sameComicAcknowledged:true),dir)
    }
    private func coordinator(_ dir: URL, _ server: Server, _ account: Account) throws -> UploadCoordinator {
        try UploadCoordinator(directory:dir,originals:OriginalStore(directory:dir.deletingLastPathComponent().appendingPathComponent("scan/originals")),accountID:"owner-a",origin:UploadOrigin(baseURL:URL(string:"https://example.invalid")!),transport:server,authorize:{try await account.current()})
    }
    /// Alpha plan M5.2/5.3: photos from the app's own camera are sent like library photos.
    func testCameraPhotosCanBePrepared() throws {
        let session = try CaptureSession(directory:root.appendingPathComponent("scan"),plan:plan())
        for (i,slot) in ["front_flat","back_flat"].enumerated() {
            let request = try session.beginSelection(for:slot)
            let photo = try session.originals.importCameraJPEG(Data(contentsOf:jpeg(CGFloat(i)/2)),capturedAt:Date(timeIntervalSince1970:1_800_000_000))
            try session.receive(photo,for:request);try session.accept(slotID:slot)
        }
        let state = try UploadCoordinator.prepare(directory:root.appendingPathComponent("upload"),snapshot:session.snapshot,originals:session.originals,accountID:"owner-a",sameComicAcknowledged:true)
        XCTAssertEqual(state.phase,.prepared)
    }
    func testProcessingBeginsBeforeCredentialAcquisitionCanSuspend() async throws {
        let (session,frozen,dir) = try prepared();let server=Server(frozen);let account=Account()
        let upload=try UploadCoordinator(directory:dir,originals:session.originals,accountID:"owner-a",
            origin:UploadOrigin(baseURL:URL(string:"https://example.invalid")!),transport:server,authorize:{
                let starts=await server.processingBeginCount;XCTAssertEqual(starts,1)
                return try await account.current()
            })
        _ = try await upload.resume()
    }
    func testTerminalAndAttentionCheckpointsObserveCommittedJournal() async throws {
        for fault in [Server.Fault.none, .unauthorized] {
            let (_,frozen,dir) = try prepared(); let server = Server(frozen,fault:fault); let account = Account()
            await server.observeCheckpoints(in:dir)
            let upload = try coordinator(dir,server,account)
            do { _ = try await upload.resume() } catch {
                XCTAssertEqual(error as? UploadFailure,.authenticationRequired)
            }
            let checkpoints = await server.observedCheckpoints()
            XCTAssertEqual(checkpoints.count,1)
            let saved = try UploadDisk.read(UploadState.self,from:dir.appendingPathComponent("upload.json"))
            XCTAssertEqual(checkpoints.first,saved)
            if fault == .none { XCTAssertEqual(saved.phase,.queued);XCTAssertEqual(saved.jobID,"job-one") }
            else { XCTAssertEqual(saved.phase,.needsAttention);XCTAssertEqual(saved.attention,.authenticationRequired) }
            // Each fixture creates a separate scan, leaving the originals intact.
            try FileManager.default.moveItem(at:root.appendingPathComponent("scan"),to:root.appendingPathComponent(UUID().uuidString))
            try FileManager.default.moveItem(at:dir,to:root.appendingPathComponent(UUID().uuidString))
        }
    }
    func testFailedFinalCommitCannotAcknowledgeProcessing() async throws {
        let (session,frozen,dir) = try prepared();let account = Account()
        let server = Server(frozen,afterComplete:{
            do {
                let journal = dir.appendingPathComponent("upload.json")
                try FileManager.default.moveItem(at:journal,to:dir.appendingPathComponent("retained-before-failure.json"))
                try FileManager.default.createDirectory(at:journal,withIntermediateDirectories:false)
            } catch { XCTFail("Failed to inject journal failure: \(error)") }
        })
        let upload = try coordinator(dir,server,account)
        do { _ = try await upload.resume();XCTFail("Final journal write must fail") } catch {}
        let checkpoints = await server.checkpointCalls();XCTAssertEqual(checkpoints,0)
        let retained = try UploadDisk.read(UploadState.self,from:dir.appendingPathComponent("retained-before-failure.json"))
        XCTAssertNil(retained.jobID);XCTAssertEqual(retained.phase,.transferring)
        for asset in frozen.assets { try session.originals.verify(asset.photo) }
    }
    func testAccountSuspensionCheckpointFollowsAttentionCommit() async throws {
        let (_,frozen,dir) = try prepared();let server = Server(frozen);let account = Account()
        await server.observeCheckpoints(in:dir)
        let upload = try coordinator(dir,server,account)
        try await upload.suspendForAccountChange()
        let checkpoints = await server.observedCheckpoints()
        XCTAssertEqual(checkpoints.count,1);XCTAssertEqual(checkpoints.first?.attention,.accountChanged)
        let cancellations = await server.cancellations();XCTAssertEqual(cancellations,1)
    }
    func testValidCompleteReceiptSurvivesCredentialAcquisitionBecomingUnavailable() async throws {
        let (session,frozen,dir) = try prepared(); let account = Account()
        let server = Server(frozen,afterComplete:{ await account.failFurtherAcquisition() })
        let upload = try coordinator(dir,server,account)
        // The server has accepted /complete. A subsequent credential acquisition
        // would refresh/fail, but that must not discard this valid acknowledgment.
        do { _ = try await upload.resume() } catch { XCTFail("Valid completion discarded: \(error)") }
        let result = await upload.state
        XCTAssertEqual(result.phase,.queued); XCTAssertEqual(result.jobID,"job-one")
        XCTAssertEqual(result.manifestSHA256,String(repeating:"a",count:64))
        let restored = try UploadDisk.read(UploadState.self,from:dir.appendingPathComponent("upload.json"))
        XCTAssertEqual(restored,result)
        for asset in frozen.assets { try session.originals.verify(asset.photo) }
        let requests = await server.counts()
        let acquisitions = await account.acquisitionCount
        XCTAssertEqual(acquisitions,requests.count + 1, "One preflight and one acquisition per dispatch; none after replies")
    }
    func testSameSubjectReloginFencesInFlightCompletionReceipt() async throws {
        let (_,frozen,dir) = try prepared(); let account = Account()
        let server = Server(frozen,afterComplete:{ await account.logoutAndReloginSameOwner() })
        do { _ = try await coordinator(dir,server,account).resume(); XCTFail("Old-generation response must stop") }
        catch { XCTAssertEqual(error as? UploadFailure,.accountChanged) }
        let state = try UploadDisk.read(UploadState.self,from:dir.appendingPathComponent("upload.json"))
        XCTAssertEqual(state.accountID,"owner-a"); XCTAssertNil(state.jobID)
        let cancellations = await server.cancellations(); XCTAssertEqual(cancellations,1)
    }
    func testInvalidLeaseIsRejectedBeforeAnyDispatch() async throws {
        let (session,frozen,dir) = try prepared(); let server = Server(frozen)
        let upload = try UploadCoordinator(directory:dir,originals:session.originals,accountID:"owner-a",
            origin:UploadOrigin(baseURL:URL(string:"https://example.invalid")!),transport:server,
            authorize:{ UploadAuthorization(accountID:"owner-a",bearerToken:"synthetic",isCurrent:{ false }) })
        do { _ = try await upload.resume(); XCTFail("Stale acquisition must not dispatch") }
        catch { XCTAssertEqual(error as? UploadFailure,.accountChanged) }
        let calls = await server.counts(); XCTAssertTrue(calls.isEmpty)
    }
    func testCoordinatorGenerationIsCheckedAfterValidityClosureYields() async throws {
        let (session,frozen,dir) = try prepared(); let server = Server(frozen); let gate = ValidityGate()
        let upload = try UploadCoordinator(directory:dir,originals:session.originals,accountID:"owner-a",
            origin:UploadOrigin(baseURL:URL(string:"https://example.invalid")!),transport:server,
            authorize:{ UploadAuthorization(accountID:"owner-a",bearerToken:"synthetic",isCurrent:{ await gate.validate() }) })
        let task = Task { try await upload.resume() }
        await gate.waitUntilChecking()
        try await upload.suspendForAccountChange()
        await gate.release()
        do { _ = try await task.value; XCTFail("Coordinator changed while lease validation yielded") }
        catch { XCTAssertEqual(error as? UploadFailure,.accountChanged) }
        let calls = await server.counts(); XCTAssertTrue(calls.isEmpty)
    }
    func testWireOriginalsProvenanceAndFractionalRestartRemainStable() async throws {
        let (session,frozen,dir) = try prepared();let account = Account();let server = Server(frozen)
        let restored = try UploadDisk.read(UploadState.self,from:dir.appendingPathComponent("upload.json"))
        XCTAssertEqual(frozen,restored)
        XCTAssertTrue(restored.assets.allSatisfy { $0.selectedAtWire.contains(".123Z") })
        let result = try await coordinator(dir,server,account).resume()
        XCTAssertEqual(result.phase,.queued);XCTAssertEqual(result.jobID,"job-one")
        XCTAssertEqual(result.serverReportedCaptureTimes.count,2)
        XCTAssertTrue(result.assets.allSatisfy { $0.photo.capturedAt == nil })
        let bodies = await server.allBodies()
        for asset in frozen.assets {
            let body = try XCTUnwrap(bodies[frozen.clientSubmissionID + "-" + asset.clientAssetID])
            let original = try Data(contentsOf:session.originals.url(for:asset.photo))
            XCTAssertNotNil(body.range(of:original))
            XCTAssertEqual(UploadDisk.hash(original),asset.photo.sha256)
            let text = String(decoding:body,as:UTF8.self)
            XCTAssertTrue(text.contains(asset.selectedAtWire));XCTAssertFalse(text.contains("name=\"captured_at\""))
        }
        for photo in session.snapshot.photos.values.compactMap(\.accepted) { try session.originals.verify(photo) }
        let calls = await server.counts();XCTAssertEqual(calls.filter{$0.hasPrefix("PUT")}.count,2)
        XCTAssertEqual(calls.last,"POST /capture-submissions/server-1/complete")
        let before = calls.count;_ = try await coordinator(dir,server,account).resume();let after = await server.counts();XCTAssertEqual(before,after.count)
        let journal = try String(contentsOf:dir.appendingPathComponent("upload.json"));XCTAssertFalse(journal.contains("sentinel-secret"))
    }
    func testLostRepliesReconcileWithoutRepeatedArchivedPhotosOrNewIdentifiers() async throws {
        for fault in [Server.Fault.lostCreate,.lostUpload,.lostComplete,.unauthorized] {
            let child = root.appendingPathComponent(UUID().uuidString);try FileManager.default.createDirectory(at:child,withIntermediateDirectories:true)
            let saved = root;root = child
            let (_,frozen,dir) = try prepared();root = saved
            let account = Account();let server = Server(frozen,fault:fault)
            do { _ = try await coordinator(dir,server,account).resume();XCTFail("failure expected") } catch {}
            let pending = try UploadDisk.read(UploadState.self,from:dir.appendingPathComponent("upload.json"))
            XCTAssertEqual(pending.phase,.needsAttention);XCTAssertNil(pending.jobID)
            let result = try await coordinator(dir,server,account).resume()
            XCTAssertEqual(result.clientSubmissionID,frozen.clientSubmissionID);XCTAssertEqual(result.jobID,"job-one")
            let calls = await server.counts();XCTAssertEqual(calls.filter{$0.hasPrefix("PUT")}.count,2)
        }
    }
    func testReceiptAndReadbackFailuresCannotMarkSubmitted() async throws {
        for fault in [Server.Fault.badHash,.badProvenance,.draftCompletion] {
            let saved = root;root = root.appendingPathComponent(UUID().uuidString)
            try FileManager.default.createDirectory(at:root,withIntermediateDirectories:true)
            let (_,frozen,dir) = try prepared();root = saved
            let server = Server(frozen,fault:fault)
            do { _ = try await coordinator(dir,server,Account()).resume();XCTFail("must reject") } catch {}
            let state = try UploadDisk.read(UploadState.self,from:dir.appendingPathComponent("upload.json"));XCTAssertEqual(state.phase,.needsAttention);XCTAssertNil(state.jobID)
            if fault != .draftCompletion { let calls = await server.counts();XCTAssertFalse(calls.contains{$0.hasSuffix("/complete")}) }
        }
    }
    func testAccountSwitchFencesUploadResponseAndPreservesOwner() async throws {
        let (_,frozen,dir) = try prepared();let account = Account()
        let server = Server(frozen,afterUpload:{await account.switchOwner()})
        do { _ = try await coordinator(dir,server,account).resume();XCTFail("owner switch must stop") } catch { XCTAssertEqual(error as? UploadFailure,.accountChanged) }
        let state = try UploadDisk.read(UploadState.self,from:dir.appendingPathComponent("upload.json"));XCTAssertEqual(state.accountID,"owner-a");XCTAssertNil(state.jobID)
        let calls = await server.counts();XCTAssertEqual(calls.filter{$0.hasPrefix("PUT")}.count,1);XCTAssertFalse(calls.contains{$0.hasSuffix("/complete")})
        let cancelled = await server.cancellations();XCTAssertEqual(cancelled,1)
        XCTAssertThrowsError(try UploadCoordinator(directory:dir,originals:OriginalStore(directory:dir.deletingLastPathComponent().appendingPathComponent("scan/originals")),accountID:"owner-b",origin:UploadOrigin(baseURL:URL(string:"https://example.invalid")!),transport:server,authorize:{try await account.current()}))
    }
    func testIncompleteOrUnacknowledgedAndTamperedOriginalRefused() async throws {
        let session = try CaptureSession(directory:root.appendingPathComponent("empty"),plan:plan())
        XCTAssertThrowsError(try UploadCoordinator.prepare(directory:root.appendingPathComponent("fail"),snapshot:session.snapshot,originals:session.originals,accountID:"owner-a",sameComicAcknowledged:true))
        let (ready,frozen,dir) = try prepared()
        XCTAssertThrowsError(try UploadCoordinator.prepare(directory:root.appendingPathComponent("no-ack"),snapshot:ready.snapshot,originals:ready.originals,accountID:"owner-a",sameComicAcknowledged:false))
        try Data("tampered".utf8).write(to:ready.originals.url(for:frozen.assets[0].photo))
        let server = Server(frozen)
        do { _ = try await coordinator(dir,server,Account()).resume();XCTFail("changed original must stop") } catch { XCTAssertEqual(error as? UploadFailure,.integrityMismatch) }
        let calls = await server.counts();XCTAssertTrue(calls.isEmpty)
    }
    func testLostCompletionThenFailedJobPreservesAcknowledgmentWithoutRetryingJob() async throws {
        let (_,frozen,dir) = try prepared(); let server = Server(frozen,fault:.lostCompleteThenFailed); let account = Account()
        do { _ = try await coordinator(dir,server,account).resume(); XCTFail("lost reply expected") } catch {}
        let result = try await coordinator(dir,server,account).resume()
        XCTAssertEqual(result.phase,.needsAttention); XCTAssertEqual(result.serverSubmissionState,"failed")
        XCTAssertEqual(result.jobID,"job-one"); XCTAssertEqual(result.manifestSHA256,String(repeating:"a",count:64))
        let calls = await server.counts(); XCTAssertEqual(calls.filter { $0.hasPrefix("PUT") }.count,2)
        _ = try await coordinator(dir,server,account).resume()
        let after = await server.counts(); XCTAssertEqual(after,calls)
    }
    func testQueuedJournalRequiresCompleteAcknowledgment() throws {
        let (_,frozen,dir) = try prepared(); let server = Server(frozen)
        for missing in ["job","manifest","state"] {
            var changed = frozen; changed.phase = .queued; changed.jobID = "job-one"
            changed.manifestSHA256 = String(repeating:"a",count:64); changed.serverSubmissionState = "queued"
            if missing == "job" { changed.jobID = nil }
            if missing == "manifest" { changed.manifestSHA256 = nil }
            if missing == "state" { changed.serverSubmissionState = nil }
            try UploadDisk.write(changed,to:dir.appendingPathComponent("upload.json"))
            XCTAssertThrowsError(try coordinator(dir,server,Account()))
        }
    }
    func testAccountCancellationStillRunsWhenJournalCannotBeWritten() async throws {
        let (session,frozen,dir) = try prepared(); let server = Server(frozen)
        let upload = try coordinator(dir,server,Account())
        let journal = dir.appendingPathComponent("upload.json")
        try FileManager.default.removeItem(at:journal)
        try FileManager.default.createDirectory(at:journal,withIntermediateDirectories:false)
        do { try await upload.suspendForAccountChange(); XCTFail("write must fail") } catch {}
        let cancellations = await server.cancellations(); XCTAssertEqual(cancellations,1)
        let checkpoints = await server.checkpointCalls(); XCTAssertEqual(checkpoints,0,"Failed journal commit must not acknowledge processing")
        for asset in frozen.assets { try session.originals.verify(asset.photo) }
    }
    func testRelocatedContainerResolvesOriginalIDsAndResumesSameSubmission() async throws {
        let saved = root!; root = saved.appendingPathComponent("container-a")
        try FileManager.default.createDirectory(at:root,withIntermediateDirectories:true)
        let (_,frozen,dir) = try prepared(); let server = Server(frozen,fault:.lostUpload); let account = Account()
        do { _ = try await coordinator(dir,server,account).resume(); XCTFail("lost upload receipt expected") } catch {}
        let moved = saved.appendingPathComponent("container-b")
        try FileManager.default.moveItem(at:root,to:moved); root = saved
        let session = try CaptureSession(directory:moved.appendingPathComponent("scan"),plan:plan())
        let uploadDirectory = moved.appendingPathComponent("upload")
        let rePrepared = try UploadCoordinator.prepare(directory:uploadDirectory,snapshot:session.snapshot,originals:session.originals,accountID:"owner-a",sameComicAcknowledged:true)
        XCTAssertEqual(rePrepared.clientSubmissionID,frozen.clientSubmissionID)
        let result = try await coordinator(uploadDirectory,server,account).resume()
        XCTAssertEqual(result.phase,.queued); XCTAssertEqual(result.jobID,"job-one")
        XCTAssertEqual(result.assets,frozen.assets)
        for asset in result.assets { try session.originals.verify(asset.photo) }
        let journal = try String(contentsOf:uploadDirectory.appendingPathComponent("upload.json"))
        XCTAssertFalse(journal.contains("container-a")); XCTAssertFalse(journal.contains("file://"))
        let calls = await server.counts(); XCTAssertEqual(calls.filter { $0.hasPrefix("PUT") }.count,2)
    }
    func testOriginAndBackgroundJournalAreAccountBoundAndSecretFree() throws {
        XCTAssertThrowsError(try UploadOrigin(baseURL:URL(string:"http://production.invalid")!))
        let origin = try UploadOrigin(baseURL:URL(string:"https://example.invalid/api")!)
        XCTAssertThrowsError(try origin.validate(URL(string:"https://other.invalid/api/capture-submissions")!))
        XCTAssertThrowsError(try origin.validate(URL(string:"https://example.invalid/elsewhere")!))
        XCTAssertThrowsError(try origin.url(".."))
        _ = try UploadOrigin(baseURL:URL(string:"http://127.0.0.1:8080")!,allowLocalHTTPForTests:true)
        let id = UUID();let directory = root.appendingPathComponent("transfers")
        let transport = try BackgroundFileTransport(directory:directory,accountID:"owner-a",scanID:id,origin:origin)
        XCTAssertEqual(transport.sessionIdentifier,BackgroundFileTransport.identifier(accountID:"owner-a",scanID:id))
        XCTAssertThrowsError(try BackgroundFileTransport(directory:directory,accountID:"owner-b",scanID:id,origin:origin))
        XCTAssertThrowsError(try BackgroundFileTransport(directory:directory,accountID:"owner-a",scanID:id,origin:UploadOrigin(baseURL:URL(string:"https://other.invalid")!)))
        let data = try String(contentsOf:directory.appendingPathComponent("background-transfers.json"));XCTAssertFalse(data.contains("Authorization"));XCTAssertFalse(data.contains("bearer"))
    }
}
