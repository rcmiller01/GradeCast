import Foundation
import SuppliedPhotoCore

/// One owner per upload directory. Host supplies current authenticated identity
/// on every request and calls suspendForAccountChange before switching accounts.
public actor UploadCoordinator {
    public private(set) var state: UploadState
    private let directory: URL
    private let originals: OriginalStore
    private let origin: UploadOrigin
    private let transport: any UploadTransport
    private let authorize: AuthorizationProvider
    private var running = false
    private var generation = 0

    public static func prepare(directory: URL, snapshot: ScanSnapshot, originals: OriginalStore,
                               accountID: String, sameComicAcknowledged: Bool) throws -> UploadState {
        try snapshot.plan.validate()
        guard !accountID.isEmpty, sameComicAcknowledged, snapshot.readyForSubmissionIntegration,
              snapshot.photos.keys.allSatisfy({ snapshot.plan.slots.map(\.id).contains($0) })
        else { throw UploadFailure.incompleteInput }
        let supported = Set(["front_flat", "back_flat", "front_angled", "back_angled", "centerfold"])
        guard Set(snapshot.plan.slots.map(\.id)).isSubset(of: supported) else { throw UploadFailure.incompleteInput }
        let assets = try snapshot.plan.orderedSlots.compactMap { slot -> FrozenAsset? in
            guard let photo = snapshot.photos[slot.id]?.accepted else { return nil }
            guard photo.byteSize > 0, photo.byteSize <= 50 * 1024 * 1024, photo.width > 0, photo.height > 0,
                  ["ios_photo_library", "ios_camera"].contains(photo.captureSource) else { throw UploadFailure.incompleteInput }
            try originals.verify(photo)
            return FrozenAsset(slot: slot.id, photo: photo,
                selectedAtWire: UploadDisk.timestamp(photo.selectedAt),
                capturedAtWire: photo.capturedAt.map(UploadDisk.timestamp))
        }
        guard !assets.isEmpty, Set(assets.map { $0.photo.sha256 }).count == assets.count,
              snapshot.plan.requiredSlots.isSubset(of: Set(assets.map(\.slot))) else { throw UploadFailure.incompleteInput }
        let next = UploadState(schemaVersion: 1, accountID: accountID, scanID: snapshot.scanID,
            capturePlan: snapshot.plan.name, planVersion: snapshot.plan.version,
            requiredSlots: snapshot.plan.requiredSlots, sameComicAcknowledged: true, assets: assets, phase: .prepared,
            serverReportedCaptureTimes: [:])
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let journal = directory.appendingPathComponent("upload.json")
        if FileManager.default.fileExists(atPath: journal.path) {
            let old = try UploadDisk.read(UploadState.self, from: journal)
            guard old.accountID == next.accountID else { throw UploadFailure.accountChanged }
            guard old.scanID == next.scanID, old.assets == next.assets, old.capturePlan == next.capturePlan,
                  old.planVersion == next.planVersion, old.requiredSlots == next.requiredSlots
            else { throw UploadFailure.invalidJournal }
            return old
        }
        try UploadDisk.write(next, to: journal)
        return next
    }

    public init(directory: URL, originals: OriginalStore, accountID: String, origin: UploadOrigin,
                transport: any UploadTransport, authorize: @escaping AuthorizationProvider) throws {
        let restored = try UploadDisk.read(UploadState.self, from: directory.appendingPathComponent("upload.json"))
        guard restored.schemaVersion == 1, restored.sameComicAcknowledged, restored.accountID == accountID else { throw UploadFailure.accountChanged }
        guard !restored.assets.isEmpty, restored.requiredSlots.isSubset(of: Set(restored.assets.map(\.slot))),
              Set(restored.assets.map(\.slot)).count == restored.assets.count else { throw UploadFailure.invalidJournal }
        if restored.phase == .queued || restored.jobID != nil {
            guard let job = restored.jobID, !job.isEmpty, let manifest = restored.manifestSHA256,
                  manifest.count == 64, manifest.allSatisfy({ $0.isHexDigit }),
                  let serverState = restored.serverSubmissionState,
                  ["queued", "audit_ready", "failed", "protected"].contains(serverState),
                  restored.phase != .queued || serverState != "failed"
            else { throw UploadFailure.invalidJournal }
        }
        self.state = restored; self.directory = directory; self.originals = originals; self.origin = origin
        self.transport = transport; self.authorize = authorize
    }

    private func commit(_ next: UploadState) throws {
        try UploadDisk.write(next, to: directory.appendingPathComponent("upload.json")); state = next
    }
    public func suspendForAccountChange() async throws {
        generation += 1
        var next = state; next.phase = .needsAttention; next.attention = .accountChanged
        do { try commit(next) }
        catch { await transport.cancelForAccountChange(); throw error }
        await transport.cancelForAccountChange()
        await transport.processingCheckpoint()
    }
    private func validate(_ auth: UploadAuthorization, epoch: Int) async throws {
        let current = await auth.isCurrent()
        // Check our generation after the closure yields, too: the host may
        // have suspended this coordinator while its account actor was busy.
        guard current, generation == epoch, auth.accountID == state.accountID else { throw UploadFailure.accountChanged }
    }
    private func credential(epoch: Int) async throws -> UploadAuthorization {
        let auth = try await authorize()
        try await validate(auth, epoch: epoch)
        guard !auth.bearerToken.isEmpty, !auth.bearerToken.contains("\n"), !auth.bearerToken.contains("\r") else { throw UploadFailure.authenticationRequired }
        return auth
    }
    private func request<T: Decodable>(_ type: T.Type, _ req: UploadRequest, epoch: Int) async throws -> T {
        try origin.validate(req.url)
        let lease = try await credential(epoch: epoch)
        let response = try await transport.send(req, bearer: lease.bearerToken)
        try await validate(lease, epoch: epoch)
        guard response.body.count <= 2 * 1024 * 1024 else { throw UploadFailure.invalidResponse }
        guard (200..<300).contains(response.status) else {
            throw response.status == 401 || response.status == 403 ? UploadFailure.authenticationRequired : UploadFailure.serverRejected
        }
        do { return try JSONDecoder().decode(type, from: response.body) }
        catch { throw UploadFailure.invalidResponse }
    }
    private func jsonBody(_ object: [String: Any], name: String) throws -> URL {
        let file = directory.appendingPathComponent(name)
        let data = try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])
        if FileManager.default.fileExists(atPath: file.path) {
            guard try Data(contentsOf: file) == data else { throw UploadFailure.integrityMismatch }
        } else { try data.write(to: file, options: .atomic); try UploadDisk.sync(file) }
        return file
    }
    private func verifyOriginal(_ asset: FrozenAsset) throws {
        let attributes = try FileManager.default.attributesOfItem(atPath: originals.url(for: asset.photo).path)
        guard (attributes[.size] as? NSNumber)?.intValue == asset.photo.byteSize,
              try UploadDisk.hashFile(originals.url(for: asset.photo)) == asset.photo.sha256 else { throw UploadFailure.integrityMismatch }
    }
    private func multipart(_ asset: FrozenAsset) throws -> (URL, String) {
        try verifyOriginal(asset)
        let boundary = "photo-" + asset.clientAssetID
        let destination = directory.appendingPathComponent(asset.clientAssetID + ".multipart")
        var metadata: [String: Any] = ["app_sha256": asset.photo.sha256, "capture_source": asset.photo.captureSource,
            "assessment_source_policy": "supplied_photos_v1", "selected_at": asset.selectedAtWire]
        if let orientation = asset.photo.exifOrientation { metadata["exif_orientation"] = orientation }
        let metadataJSON = String(decoding: try JSONSerialization.data(withJSONObject: metadata, options: [.sortedKeys]), as: UTF8.self)
        var fields = [("client_asset_id", asset.clientAssetID), ("metadata_json", metadataJSON)]
        if let captured = asset.capturedAtWire { fields.append(("captured_at", captured)) }
        // Rebuild from verified originals into a new file, then atomically replace.
        let temporary = directory.appendingPathComponent(UUID().uuidString + ".tmp")
        FileManager.default.createFile(atPath: temporary.path, contents: nil)
        let output = try FileHandle(forWritingTo: temporary)
        do {
            for (name, value) in fields {
                try output.write(contentsOf: Data("--\(boundary)\r\nContent-Disposition: form-data; name=\"\(name)\"\r\n\r\n\(value)\r\n".utf8))
            }
            try output.write(contentsOf: Data("--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"\(asset.clientAssetID).jpg\"\r\nContent-Type: image/jpeg\r\n\r\n".utf8))
            let input = try FileHandle(forReadingFrom: originals.url(for: asset.photo)); defer { try? input.close() }
            while let chunk = try input.read(upToCount: 65_536), !chunk.isEmpty { try output.write(contentsOf: chunk) }
            try output.write(contentsOf: Data("\r\n--\(boundary)--\r\n".utf8)); try output.synchronize(); try output.close()
            if FileManager.default.fileExists(atPath: destination.path) {
                guard try UploadDisk.hashFile(destination) == UploadDisk.hashFile(temporary) else { throw UploadFailure.integrityMismatch }
                try FileManager.default.removeItem(at: temporary)
            } else { try FileManager.default.moveItem(at: temporary, to: destination); try UploadDisk.sync(destination) }
        } catch { try? output.close(); try? FileManager.default.removeItem(at: temporary); throw error }
        return (destination, "multipart/form-data; boundary=\(boundary)")
    }
    private func checkSubmission(_ submission: Submission) throws {
        guard !submission.submissionID.isEmpty, submission.clientSubmissionID == state.clientSubmissionID,
              submission.capturePlan == state.capturePlan, submission.contractVersion == "capture_v1",
              state.submissionID == nil || state.submissionID == submission.submissionID else { throw UploadFailure.invalidResponse }
    }
    private func matching(_ asset: FrozenAsset, in submission: Submission) throws -> Bool {
        let current = submission.assets.filter { $0.slot == asset.slot && $0.state == "current" }
        guard current.count <= 1 else { throw UploadFailure.invalidResponse }
        guard let actual = current.first else { return false }
        guard actual.submissionID == submission.submissionID, !actual.assetID.isEmpty,
              actual.clientAssetID == asset.clientAssetID, actual.sha256 == asset.photo.sha256,
              actual.byteSize == asset.photo.byteSize, actual.captureSource == asset.photo.captureSource,
              UploadDisk.date(actual.archivedAt) != nil,
              let selected = actual.selectedAt, let selectedDate = UploadDisk.date(selected),
              let expectedDate = UploadDisk.date(asset.selectedAtWire), abs(selectedDate.timeIntervalSince(expectedDate)) < 0.002
        else { throw UploadFailure.integrityMismatch }
        if let expected = asset.capturedAtWire {
            guard let actualTime = actual.capturedAt.flatMap(UploadDisk.date), let expectedTime = UploadDisk.date(expected),
                  abs(actualTime.timeIntervalSince(expectedTime)) < 0.002 else { throw UploadFailure.integrityMismatch }
        } else if let reported = actual.capturedAt {
            guard UploadDisk.date(reported) != nil else { throw UploadFailure.invalidResponse }
            var next = state; next.serverReportedCaptureTimes[asset.slot] = reported; try commit(next)
        }
        return true
    }

    /// Explicit start/resume, never a timed application retry loop. Restore the
    /// transport with the same account/session identifier before invoking this.
    @discardableResult public func resume() async throws -> UploadState {
        guard !running else { throw UploadFailure.alreadyRunning }
        running = true; defer { running = false }
        let epoch = generation
        await transport.processingBegan()
        do {
            _ = try await credential(epoch: epoch)
            if state.jobID != nil {
                await transport.processingCheckpoint()
                return state
            }
            for asset in state.assets { try verifyOriginal(asset) }
            var next = state; next.phase = .transferring; next.attention = nil; try commit(next)
            let create = try jsonBody(["client_submission_id": state.clientSubmissionID, "capture_plan": state.capturePlan,
                "contract_version": "capture_v1", "device_metadata": ["device_role": "upload_device", "platform": "ios"],
                "dataset_use_allowed": false], name: "create.json")
            let submission: Submission
            if let id = state.submissionID {
                submission = try await request(Submission.self, UploadRequest(operationID: "read-" + id, url: origin.url("capture-submissions", id), method: "GET"), epoch: epoch)
            } else {
                submission = try await request(Submission.self, UploadRequest(operationID: state.clientSubmissionID + "-create", url: origin.url("capture-submissions"), method: "POST", bodyFile: create, contentType: "application/json"), epoch: epoch)
            }
            try checkSubmission(submission)
            next = state; next.submissionID = submission.submissionID; try commit(next)
            for asset in state.assets {
                if try matching(asset, in: submission) { continue }
                let (file, contentType) = try multipart(asset)
                let receipt = try await request(ArchiveReceipt.self, UploadRequest(operationID: state.clientSubmissionID + "-" + asset.clientAssetID,
                    url: origin.url("capture-submissions", submission.submissionID, "slots", asset.slot), method: "PUT", bodyFile: file, contentType: contentType), epoch: epoch)
                guard receipt.submissionID == submission.submissionID, receipt.slot == asset.slot,
                      receipt.clientAssetID == asset.clientAssetID, receipt.sha256 == asset.photo.sha256,
                      receipt.byteSize == asset.photo.byteSize, !receipt.assetID.isEmpty, UploadDisk.date(receipt.archivedAt) != nil
                else { throw UploadFailure.integrityMismatch }
            }
            let readback = try await request(Submission.self, UploadRequest(operationID: "read-" + submission.submissionID,
                url: origin.url("capture-submissions", submission.submissionID), method: "GET"), epoch: epoch)
            try checkSubmission(readback)
            let currentSlots = Set(readback.assets.filter { $0.state == "current" }.map(\.slot))
            guard currentSlots == Set(state.assets.map(\.slot)), state.requiredSlots.isSubset(of: currentSlots) else { throw UploadFailure.integrityMismatch }
            for asset in state.assets { guard try matching(asset, in: readback) else { throw UploadFailure.integrityMismatch } }
            let completeBody = try jsonBody([:], name: "complete.json")
            let completed = try await request(CompleteReceipt.self, UploadRequest(operationID: state.clientSubmissionID + "-complete",
                url: origin.url("capture-submissions", submission.submissionID, "complete"), method: "POST", bodyFile: completeBody, contentType: "application/json"), epoch: epoch)
            guard completed.submissionID == submission.submissionID, ["queued", "audit_ready", "failed", "protected"].contains(completed.state),
                  !completed.jobID.isEmpty, completed.manifestSha256.count == 64,
                  completed.manifestSha256.allSatisfy({ $0.isHexDigit }) else { throw UploadFailure.invalidResponse }
            next = state; next.phase = completed.state == "failed" ? .needsAttention : .queued
            next.jobID = completed.jobID; next.manifestSHA256 = completed.manifestSha256
            next.serverSubmissionState = completed.state
            next.attention = completed.state == "failed" ? .serverRejected : nil
            try commit(next)
            await transport.processingCheckpoint()
            return state
        } catch {
            let failure = error as? UploadFailure ?? .networkInterrupted
            if failure == .accountChanged { await transport.cancelForAccountChange() }
            var next = state; next.phase = .needsAttention; next.attention = failure; try commit(next)
            await transport.processingCheckpoint()
            throw failure
        }
    }
}
