import CryptoKit
import Darwin
import Foundation
import SuppliedPhotoCore

public enum UploadFailure: String, Error, Codable, Sendable {
    case incompleteInput, integrityMismatch, accountChanged, invalidResponse, untrustedOrigin
    case authenticationRequired, serverRejected, networkInterrupted, alreadyRunning, invalidJournal
}

/// Runtime-only credential. Never encoded in upload journals or diagnostics.
public struct UploadAuthorization: Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    public let accountID: String
    public let bearerToken: String
    /// Non-network account/generation check for this exact authorization lease.
    /// Do not refresh credentials or reject token expiry here: an already
    /// received server acknowledgment must survive expiry during transport.
    public let isCurrent: @Sendable () async -> Bool
    public init(accountID: String, bearerToken: String, isCurrent: @escaping @Sendable () async -> Bool) {
        self.accountID = accountID; self.bearerToken = bearerToken; self.isCurrent = isCurrent
    }
    public var description: String { "UploadAuthorization(<redacted>)" }
    public var debugDescription: String { description }
}
public typealias AuthorizationProvider = @Sendable () async throws -> UploadAuthorization

public struct UploadRequest: Sendable {
    public let operationID: String
    public let url: URL
    public let method: String
    public let bodyFile: URL?
    public let contentType: String?
    public init(operationID: String, url: URL, method: String, bodyFile: URL? = nil, contentType: String? = nil) {
        self.operationID = operationID; self.url = url; self.method = method
        self.bodyFile = bodyFile; self.contentType = contentType
    }
}
public struct UploadResponse: Sendable {
    public let status: Int
    public let body: Data
    public init(status: Int, body: Data) { self.status = status; self.body = body }
}
public protocol UploadTransport: Sendable {
    func send(_ request: UploadRequest, bearer: String) async throws -> UploadResponse
    func cancelForAccountChange() async
    /// Called only after the coordinator has durably committed terminal or
    /// attention state. The native transport also checkpoints after durable
    /// scheduling of the next OS task. This does not await that task's result.
    func processingCheckpoint() async
    /// Begins application processing before authorization can suspend. A prior
    /// terminal checkpoint cannot release this new run's background wake.
    func processingBegan() async
}

public struct UploadOrigin: Sendable {
    public let baseURL: URL
    private let localTest: Bool
    public init(baseURL: URL, allowLocalHTTPForTests: Bool = false) throws {
        let local = ["localhost", "127.0.0.1", "::1"].contains(baseURL.host ?? "")
        guard baseURL.user == nil, baseURL.password == nil, baseURL.query == nil,
              baseURL.fragment == nil, baseURL.host != nil,
              baseURL.scheme == "https" || (allowLocalHTTPForTests && local && baseURL.scheme == "http")
        else { throw UploadFailure.untrustedOrigin }
        self.baseURL = baseURL; self.localTest = allowLocalHTTPForTests
    }
    public func url(_ components: String...) throws -> URL {
        var result = baseURL
        for component in components {
            guard !component.isEmpty, component.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || "-_".contains($0)) })
            else { throw UploadFailure.untrustedOrigin }
            result.appendPathComponent(component)
        }
        try validate(result); return result
    }
    public func validate(_ url: URL) throws {
        guard url.scheme == baseURL.scheme, url.host == baseURL.host, url.port == baseURL.port,
              url.user == nil, url.password == nil, url.query == nil, url.fragment == nil,
              url.path.hasPrefix(baseURL.path.hasSuffix("/") ? baseURL.path : baseURL.path + "/") || url.path == baseURL.path
        else { throw UploadFailure.untrustedOrigin }
    }
}

struct FrozenAsset: Codable, Equatable, Sendable {
    let slot: String
    let photo: OriginalPhoto
    let selectedAtWire: String
    let capturedAtWire: String?
    var clientAssetID: String { photo.id.uuidString.lowercased() }
}
public struct UploadState: Codable, Equatable, Sendable {
    public enum Phase: String, Codable, Sendable { case prepared, transferring, needsAttention, queued }
    public let schemaVersion: Int
    public let accountID: String
    public let scanID: UUID
    public let capturePlan: String
    public let planVersion: Int
    public let requiredSlots: Set<String>
    public let sameComicAcknowledged: Bool
    let assets: [FrozenAsset]
    public var submissionID: String?
    public var phase: Phase
    public var jobID: String?
    public var serverSubmissionState: String?
    public var manifestSHA256: String?
    public var attention: UploadFailure?
    public var serverReportedCaptureTimes: [String: String]
    public var clientSubmissionID: String { "ios-" + scanID.uuidString.lowercased() }
}

struct Submission: Decodable {
    let submissionID: String
    let clientSubmissionID: String
    let capturePlan: String
    let contractVersion: String
    let state: String
    let assets: [AssetView]
}
struct AssetView: Decodable {
    let submissionID: String
    let assetID: String
    let clientAssetID: String
    let slot: String
    let byteSize: Int
    let sha256: String
    let archivedAt: String
    let state: String
    let captureSource: String
    let capturedAt: String?
    let selectedAt: String?
}
struct ArchiveReceipt: Decodable {
    let submissionID: String
    let assetID: String
    let clientAssetID: String
    let slot: String
    let byteSize: Int
    let sha256: String
    let archivedAt: String
}
struct CompleteReceipt: Decodable {
    let submissionID: String
    let state: String
    let jobID: String
    let manifestSha256: String
}
// Explicit keys avoid convertFromSnakeCase's ID/Id acronym mismatch.
extension Submission { enum CodingKeys: String, CodingKey {
    case submissionID = "submission_id", clientSubmissionID = "client_submission_id", capturePlan = "capture_plan", contractVersion = "contract_version", state, assets
} }
extension AssetView { enum CodingKeys: String, CodingKey {
    case submissionID = "submission_id", assetID = "asset_id", clientAssetID = "client_asset_id", slot, byteSize = "byte_size", sha256, archivedAt = "archived_at", state, captureSource = "capture_source", capturedAt = "captured_at", selectedAt = "selected_at"
} }
extension ArchiveReceipt { enum CodingKeys: String, CodingKey {
    case submissionID = "submission_id", assetID = "asset_id", clientAssetID = "client_asset_id", slot, byteSize = "byte_size", sha256, archivedAt = "archived_at"
} }
extension CompleteReceipt { enum CodingKeys: String, CodingKey {
    case submissionID = "submission_id", state, jobID = "job_id", manifestSha256 = "manifest_sha256"
} }

enum UploadDisk {
    static func hash(_ data: Data) -> String { SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined() }
    static func hashFile(_ url: URL) throws -> String {
        let file = try FileHandle(forReadingFrom: url); defer { try? file.close() }
        var hash = SHA256()
        while let chunk = try file.read(upToCount: 65_536), !chunk.isEmpty { hash.update(data: chunk) }
        return hash.finalize().map { String(format: "%02x", $0) }.joined()
    }
    static func write<T: Encodable>(_ value: T, to url: URL) throws {
        let encoder = JSONEncoder(); encoder.outputFormatting = [.sortedKeys]
        try encoder.encode(value).write(to: url, options: .atomic); try sync(url)
    }
    static func read<T: Decodable>(_ type: T.Type, from url: URL) throws -> T {
        let decoder = JSONDecoder()
        return try decoder.decode(type, from: Data(contentsOf: url))
    }
    static func sync(_ url: URL) throws {
        let file = try FileHandle(forWritingTo: url); defer { try? file.close() }; try file.synchronize()
        let descriptor = open(url.deletingLastPathComponent().path, O_RDONLY)
        guard descriptor >= 0 else { throw UploadFailure.invalidJournal }
        defer { close(descriptor) }; guard fsync(descriptor) == 0 else { throw UploadFailure.invalidJournal }
    }
    static func timestamp(_ date: Date) -> String {
        let formatter = ISO8601DateFormatter(); formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter.string(from: date)
    }
    static func date(_ value: String) -> Date? {
        let formatter = ISO8601DateFormatter(); formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter.date(from: value) ?? ISO8601DateFormatter().date(from: value)
    }
}
