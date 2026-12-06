import Foundation

public struct ServedGuide: Codable, Equatable, Sendable {
    public let key: String
    public let title: String
    public let body: String
    public let tip: String?
}

public struct ServedSlot: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let archetype: String
    public let order: Int
    public let requiredForCapture: Bool
    public let requiredForFinalization: Bool
    public let guide: ServedGuide

    enum CodingKeys: String, CodingKey {
        case id, archetype, order, guide
        case requiredForCapture = "required_for_capture"
        case requiredForFinalization = "required_for_finalization"
    }
}

/// Decodes a single /grading-pipeline/slot-plans/{name} response.
/// Persist this served snapshot with the scan; never silently replace its plan.
public struct ServedPlan: Codable, Equatable, Sendable {
    public let name: String
    public let version: Int
    public let captureAPIEnabled: Bool
    public let captureSubmissionRequiredSlots: [String]
    public let slots: [ServedSlot]

    enum CodingKeys: String, CodingKey {
        case name, version, slots
        case captureAPIEnabled = "capture_api_enabled"
        case captureSubmissionRequiredSlots = "capture_submission_required_slots"
    }

    public var orderedSlots: [ServedSlot] { slots.sorted { $0.order < $1.order } }
    public var requiredSlots: Set<String> {
        Set(captureSubmissionRequiredSlots).union(slots.filter {
            $0.requiredForCapture || $0.requiredForFinalization
        }.map(\.id))
    }

    public func validate() throws {
        let ids = slots.map(\.id)
        guard !name.isEmpty, version > 0, captureAPIEnabled, !ids.isEmpty,
              ids.allSatisfy({ !$0.isEmpty }), Set(ids).count == ids.count,
              slots.map(\.order).sorted() == Array(1...slots.count),
              !captureSubmissionRequiredSlots.isEmpty,
              Set(captureSubmissionRequiredSlots).count == captureSubmissionRequiredSlots.count,
              Set(captureSubmissionRequiredSlots).isSubset(of: Set(ids)),
              slots.allSatisfy({ !$0.guide.title.isEmpty && !$0.guide.key.isEmpty })
        else { throw CaptureError.invalidPlan }
    }
}

public enum CaptureError: Error, LocalizedError, Equatable {
    case invalidPlan, unsupportedImage, wrongSlot, staleSelection, duplicateImage
    case noReview, integrityMismatch, invalidState

    public var errorDescription: String? {
        switch self {
        case .invalidPlan: return "This capture plan is incomplete or unavailable for uploads."
        case .unsupportedImage: return "Choose a JPEG photo. HEIC and other formats are not supported; no conversion was made."
        case .wrongSlot: return "That view is not part of this scan."
        case .staleSelection: return "This selection no longer belongs to the open view. Please select it again."
        case .duplicateImage: return "This photo is already assigned to another view. Choose that view's own photo."
        case .noReview: return "Select a photo to review first."
        case .integrityMismatch: return "A saved original could not be verified. It has been retained for recovery."
        case .invalidState: return "The saved scan could not be restored safely. Its files have been retained."
        }
    }
}
