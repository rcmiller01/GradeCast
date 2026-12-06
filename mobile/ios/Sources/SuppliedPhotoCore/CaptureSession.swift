import Foundation

public struct SlotPhotos: Codable, Equatable, Sendable {
    public var accepted: OriginalPhoto?
    public var review: OriginalPhoto?
}

public struct SelectionRequest: Codable, Equatable, Identifiable, Sendable {
    public let id: UUID
    public let slotID: String
}

public struct RetainedPhotoAttempt: Codable, Equatable, Sendable {
    public let slotID: String
    public let photo: OriginalPhoto
    public let reason: String
    public let recordedAt: Date
}

public struct ScanSnapshot: Codable, Equatable, Sendable {
    public let schemaVersion: Int
    public let scanID: UUID
    public let plan: ServedPlan
    public var selectedSlotID: String
    public var photos: [String: SlotPhotos]
    public var pendingSelection: SelectionRequest?
    public var retainedAttempts: [RetainedPhotoAttempt]

    /// Local review readiness only; no server submission/receipt is implied.
    public var readyForSubmissionIntegration: Bool {
        pendingSelection == nil && photos.values.allSatisfy { $0.review == nil }
            && plan.requiredSlots.allSatisfy { photos[$0]?.accepted != nil }
    }
}

/// One serialized owner (the UI main actor) must operate each scan directory.
/// Persist-first state changes leave memory untouched if an atomic write fails.
/// Unreferenced files after interruption are retained, never guessed/deleted.
public final class CaptureSession {
    public private(set) var snapshot: ScanSnapshot
    public let originals: OriginalStore
    private let manifest: URL

    public init(directory: URL, plan: ServedPlan? = nil) throws {
        manifest = directory.appendingPathComponent("scan.json")
        originals = try OriginalStore(directory: directory.appendingPathComponent("originals", isDirectory: true))
        if FileManager.default.fileExists(atPath: manifest.path) {
            snapshot = try JSONDecoder().decode(ScanSnapshot.self, from: Data(contentsOf: manifest))
            try snapshot.plan.validate()
            guard snapshot.schemaVersion == 1,
                  Set(snapshot.photos.keys) == Set(snapshot.plan.slots.map(\.id)),
                  snapshot.photos[snapshot.selectedSlotID] != nil,
                  snapshot.pendingSelection.map({ snapshot.photos[$0.slotID] != nil }) ?? true
            else { throw CaptureError.invalidState }
            if let plan, plan != snapshot.plan { throw CaptureError.invalidPlan }
            var hashes = Set<String>()
            for value in snapshot.photos.values {
                for photo in [value.accepted, value.review].compactMap({ $0 }) {
                    try originals.verify(photo)
                    guard hashes.insert(photo.sha256).inserted else { throw CaptureError.invalidState }
                }
            }
            for attempt in snapshot.retainedAttempts {
                guard snapshot.photos[attempt.slotID] != nil else { throw CaptureError.invalidState }
                try originals.verify(attempt.photo)
            }
        } else {
            guard let plan else { throw CaptureError.invalidState }
            try plan.validate()
            snapshot = ScanSnapshot(schemaVersion: 1, scanID: UUID(), plan: plan,
                selectedSlotID: plan.orderedSlots[0].id,
                photos: Dictionary(uniqueKeysWithValues: plan.slots.map { ($0.id, SlotPhotos()) }),
                pendingSelection: nil, retainedAttempts: [])
            try persist(snapshot)
        }
    }

    private func persist(_ next: ScanSnapshot) throws {
        try JSONEncoder().encode(next).write(to: manifest, options: .atomic)
        try FileDurability.syncFile(manifest)
        try FileDurability.syncDirectory(manifest.deletingLastPathComponent())
    }

    private func commit(_ next: ScanSnapshot) throws {
        try persist(next)
        snapshot = next
    }

    public func selectSlot(_ slotID: String) throws {
        guard snapshot.photos[slotID] != nil else { throw CaptureError.wrongSlot }
        var next = snapshot
        next.selectedSlotID = slotID
        // In-flight provider results carry a token and cannot land in this view.
        next.pendingSelection = nil
        try commit(next)
    }

    public func beginSelection(for slotID: String) throws -> SelectionRequest {
        guard snapshot.photos[slotID] != nil else { throw CaptureError.wrongSlot }
        let request = SelectionRequest(id: UUID(), slotID: slotID)
        var next = snapshot
        next.selectedSlotID = slotID
        next.pendingSelection = request
        try commit(next)
        return request
    }

    public func cancelSelection(_ request: SelectionRequest) throws {
        guard snapshot.pendingSelection == request else { throw CaptureError.staleSelection }
        var next = snapshot
        next.pendingSelection = nil
        try commit(next)
    }

    public func receive(_ photo: OriginalPhoto, for request: SelectionRequest) throws {
        guard snapshot.pendingSelection == request else { throw CaptureError.staleSelection }
        try originals.verify(photo)
        let assigned = snapshot.photos.values.flatMap { [$0.accepted, $0.review].compactMap { $0 } }
        guard !assigned.contains(where: { $0.sha256 == photo.sha256 }) else { throw CaptureError.duplicateImage }
        var next = snapshot
        if let previous = next.photos[request.slotID]?.review {
            next.retainedAttempts.append(RetainedPhotoAttempt(slotID: request.slotID,
                photo: previous, reason: "review_replaced", recordedAt: Date()))
        }
        next.photos[request.slotID]?.review = photo
        next.pendingSelection = nil
        try commit(next)
    }

    public func accept(slotID: String) throws {
        guard let slot = snapshot.photos[slotID] else { throw CaptureError.wrongSlot }
        guard let photo = slot.review else { throw CaptureError.noReview }
        try originals.verify(photo)
        var next = snapshot
        if let previous = slot.accepted {
            next.retainedAttempts.append(RetainedPhotoAttempt(slotID: slotID,
                photo: previous, reason: "accepted_replaced", recordedAt: Date()))
        }
        next.photos[slotID] = SlotPhotos(accepted: photo)
        next.pendingSelection = nil
        next.selectedSlotID = snapshot.plan.orderedSlots.first {
            snapshot.plan.requiredSlots.contains($0.id) && next.photos[$0.id]?.accepted == nil
        }?.id ?? slotID
        try commit(next)
        // Older accepted replacements are retained; this feature has no archive
        // receipt lifecycle with which to decide whether they may be removed.
    }

    public func retake(slotID: String) throws {
        guard let slot = snapshot.photos[slotID] else { throw CaptureError.wrongSlot }
        guard let rejected = slot.review else { throw CaptureError.noReview }
        var next = snapshot
        next.retainedAttempts.append(RetainedPhotoAttempt(slotID: slotID,
            photo: rejected, reason: "retake", recordedAt: Date()))
        next.photos[slotID]?.review = nil
        next.pendingSelection = nil
        try commit(next)
        // Keep immutable original and explicit rejected-attempt provenance.
        // Cleanup requires a later reviewed archive/retention policy.
    }
}
